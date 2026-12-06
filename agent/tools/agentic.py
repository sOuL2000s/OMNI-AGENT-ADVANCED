# agent/tools/agentic.py
"""Higher-order tools that make the harness behave like an autonomous agent:

  todo           — a visible, persistent plan the model keeps up to date
  delegate_task  — hand sub-goals to isolated sub-agents (optionally in parallel)
  execute_python — run a Python snippet and get its output (data crunching,
                   quick calculations, file munging) without a shell dance
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .registry import tool, get_cancel, get_run, capture_context, apply_context
from ..safety import confirm

# ---------------------------------------------------------------- todo
_TODO_LOCK = threading.RLock()
_STATUSES = ("pending", "in_progress", "completed", "cancelled")
_MARK = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]", "cancelled": "[-]"}


def _todo_path(cfg) -> Path:
    sid = (get_run().get("session_id") or "cli")
    safe = "".join(c for c in str(sid) if c.isalnum() or c in "-_")[:64] or "cli"
    d = cfg.data_dir / "todos"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{safe}.json"


def load_todos(cfg) -> list:
    try:
        return json.loads(_todo_path(cfg).read_text(encoding="utf-8"))
    except Exception:
        return []


def format_todos(items) -> str:
    if not items:
        return ""
    return "\n".join(f"{_MARK.get(t.get('status'), '[ ]')} {t.get('id')}. {t.get('content')}"
                     for t in items)


@tool(
    "todo",
    "Plan and track multi-step work. Call with `todos` to create/replace the "
    "list (merge=false) or to update items by id (merge=true); call with no "
    "arguments to read it. Use it at the START of any task with 3+ steps, mark "
    "exactly one item in_progress, and mark items completed as you finish them. "
    "Statuses: pending, in_progress, completed, cancelled.",
    {"todos": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string", "description": "short unique id, e.g. 1"},
        "content": {"type": "string", "description": "what to do"},
        "status": {"type": "string", "enum": list(_STATUSES)}},
        "required": ["id", "content", "status"]}},
     "merge": {"type": "boolean", "description": "update by id instead of replacing the list"}},
    [],
)
def todo(cfg, todos=None, merge=False):
    with _TODO_LOCK:
        cur = load_todos(cfg)
        if todos is None:
            return format_todos(cur) or "(todo list is empty)"
        if not isinstance(todos, list):
            return "ERROR: `todos` must be a list of {id, content, status}"
        norm = []
        for i, t in enumerate(todos):
            if not isinstance(t, dict):
                return f"ERROR: todo {i} is not an object"
            st = str(t.get("status") or "pending").lower()
            if st not in _STATUSES:
                st = "pending"
            norm.append({"id": str(t.get("id") or i + 1),
                         "content": str(t.get("content") or "").strip(), "status": st})
        if merge:
            by = {t["id"]: t for t in cur}
            for t in norm:
                if t["id"] in by:
                    if t["content"]:
                        by[t["id"]]["content"] = t["content"]
                    by[t["id"]]["status"] = t["status"]
                else:
                    by[t["id"]] = t
                    cur.append(t)
            new = cur
        else:
            new = norm
        try:
            _todo_path(cfg).write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        done = sum(1 for t in new if t["status"] in ("completed", "cancelled"))
        return f"{done}/{len(new)} done\n" + format_todos(new)


# ---------------------------------------------------------------- delegation
# Sub-agents must not touch long-lived state or spawn more sub-agents.
CHILD_DENIED = {
    "delegate_task", "memory_save", "memory_store_fact", "memory_delete",
    "memory_delete_fact", "memory_clear_all", "skill_save", "skill_patch",
    "skill_delete", "skill_rollback", "schedule_task", "cancel_schedule",
    "admin_add_key", "admin_remove_key", "admin_set_pool_model", "admin_set_setting",
    "admin_add_mcp_server", "admin_remove_mcp_server", "admin_save_skill",
}
MAX_PARALLEL_CHILDREN = 4
MAX_CHILD_TURNS = 30


@tool(
    "delegate_task",
    "Hand work to an isolated sub-agent that has its own fresh context and the "
    "same tools (minus memory/skills/admin/scheduling). Use it for self-contained "
    "side-quests — researching a library, scanning a large folder, running a long "
    "investigation — so the main conversation stays small. The sub-agent returns "
    "ONE final report. For several independent jobs pass `tasks`; they run in "
    "parallel. Give each a complete goal and all context it needs: it cannot see "
    "this conversation.",
    {"goal": {"type": "string", "description": "what the sub-agent must accomplish"},
     "context": {"type": "string", "description": "everything it needs to know (paths, constraints)"},
     "tasks": {"type": "array", "items": {"type": "object", "properties": {
         "goal": {"type": "string"}, "context": {"type": "string"}},
         "required": ["goal"]},
         "description": "several independent sub-tasks to run in parallel"},
     "max_turns": {"type": "integer", "description": f"tool-use turns allowed (default 20, max {MAX_CHILD_TURNS})"}},
    [],
)
def delegate_task(cfg, goal=None, context="", tasks=None, max_turns=20):
    run = get_run()
    if int(run.get("depth") or 0) >= 1:
        return "ERROR: sub-agents cannot delegate further."
    jobs = []
    if tasks:
        if not isinstance(tasks, list):
            return "ERROR: `tasks` must be a list of {goal, context}"
        for t in tasks[:8]:
            if isinstance(t, dict) and str(t.get("goal") or "").strip():
                jobs.append((str(t["goal"]).strip(), str(t.get("context") or "")))
    if goal and str(goal).strip():
        jobs.insert(0, (str(goal).strip(), str(context or "")))
    if not jobs:
        return "ERROR: give a `goal` (or `tasks`)."
    try:
        max_turns = max(2, min(int(max_turns or 20), MAX_CHILD_TURNS))
    except (TypeError, ValueError):
        max_turns = 20

    from .. import loop as _loop
    ctx = capture_context()
    parent_cancel = get_cancel()
    emit = _loop._emit

    def work(n, goal_, ctx_text):
        c = dict(ctx)
        c["run"] = dict(ctx.get("run") or {}, depth=int(run.get("depth") or 0) + 1,
                        denied=sorted(set(ctx.get("run", {}).get("denied") or ()) | CHILD_DENIED),
                        session_id=f"{run.get('session_id') or 'cli'}-sub{n}")
        apply_context(c)
        t0 = time.time()
        emit("notice", f"↳ sub-agent {n} started: {goal_[:100]}")
        try:
            out = _loop.run_subagent(cfg, goal_, ctx_text, max_turns=max_turns,
                                     cancel=parent_cancel, tag=f"sub{n}")
        except Exception as e:  # never let one child kill the batch
            out = f"ERROR: sub-agent crashed: {type(e).__name__}: {e}"
        emit("notice", f"↳ sub-agent {n} finished in {int(time.time() - t0)}s")
        return n, out

    results = {}
    if len(jobs) == 1:
        # run in a worker thread anyway: apply_context() must not leak into
        # the caller's thread-local state.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="omni-sub") as ex:
            n, out = ex.submit(work, 1, *jobs[0]).result()
            results[n] = out
        return out
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_CHILDREN, len(jobs)),
                            thread_name_prefix="omni-sub") as ex:
        futs = [ex.submit(work, i + 1, g, c) for i, (g, c) in enumerate(jobs)]
        for f in futs:
            n, out = f.result()
            results[n] = out
    return "\n\n".join(f"=== sub-agent {n}: {jobs[n - 1][0][:80]} ===\n{results[n]}"
                       for n in sorted(results))


# ---------------------------------------------------------------- python
def _python_exe():
    if not getattr(sys, "frozen", False) and sys.executable:
        return sys.executable
    return shutil.which("python3") or shutil.which("python") or shutil.which("py")


@tool(
    "execute_python",
    "Run a Python 3 script and return its stdout/stderr. Good for calculations, "
    "parsing/transforming data, bulk file edits and quick experiments — often "
    "cheaper than many separate tool calls. The working directory is the "
    "workspace. Print what you want to see. Asks for approval.",
    {"code": {"type": "string", "description": "complete Python source"},
     "timeout": {"type": "integer", "description": "seconds (default 60, max 600)"}},
    ["code"],
)
def execute_python(cfg, code, timeout=60):
    exe = _python_exe()
    if not exe:
        return "ERROR: no Python interpreter found on PATH (install Python 3 to use execute_python)."
    try:
        timeout = max(1, min(int(timeout or 60), 600))
    except (TypeError, ValueError):
        timeout = 60
    preview = " ".join(code.strip().split())[:160]
    confirm(cfg, f"Run Python: {preview}", tool="execute_python")
    tmpd = cfg.data_dir / "tmp"
    tmpd.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".py", dir=str(tmpd))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(code)
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        kw = dict(cwd=str(cfg.workspace), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                  stdin=subprocess.DEVNULL, env=env)
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        proc = subprocess.Popen([exe, "-u", path], **kw)
        cancel = get_cancel()
        deadline = time.time() + timeout
        chunks = []

        def reader():
            for line in iter(proc.stdout.readline, b""):
                chunks.append(line)
        th = threading.Thread(target=reader, daemon=True)
        th.start()
        killed = None
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                killed = "cancelled"
                break
            if time.time() > deadline:
                killed = f"timed out after {timeout}s"
                break
            time.sleep(0.05)
        if killed:
            try:
                from . import shell as _sh
                _sh._kill_tree(proc)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        th.join(timeout=2)
        out = b"".join(chunks).decode("utf-8", "replace")
        if len(out) > 12000:
            out = out[:6000] + "\n...[output truncated]...\n" + out[-5000:]
        if killed:
            return f"ERROR: python {killed}.\n{out}"
        rc = proc.returncode
        if rc != 0:
            return f"ERROR: exit code {rc}\n{out}"
        return out.strip() or "(no output)"
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
