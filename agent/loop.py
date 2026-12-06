# agent/loop.py
"""Tool loop with parallel read-only tool calls, self-healing retries and
rich events. Version 2.4 adds:

  * a live progress clock (elapsed + stage) that the web UI can render,
  * background self-learning (learning.observe_tool / observe_turn),
  * preference mining after a successful answer,
  * a soft 'still working' notice so the user never sees a frozen chat,
  * diagnostic routing: raw errors go to logs, the chat stays clean.
"""
import hashlib
import json
import os
import platform
import re
import sys
import threading
import time
import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import llm, logs, learning, context as _context, reflect as _reflect
from .tools import schemas, call, TOOLS
from .tools.memory import (recent, get_all_facts_formatted, memory_save,
                           memory_store_fact, index_session)
from .tools.registry import (set_cancel as _set_tool_cancel, set_run, get_run,
                             capture_context, apply_context)
from .tools import shell as _shell
from .tools import skills as _skills

SYSTEM = """You are Omni, a precise, autonomous assistant working on the user's real computer.
Today: {datetime}
Platform: {platform}
Workspace (default folder for relative paths): {ws}
You have full read/write access to the user's filesystem (subject to approval). You have tools for
files, code editing, shell, Python execution, web, Word/Excel/PowerPoint editing, long-term memory,
past-conversation search, skills, planning (todo), sub-agents (delegate_task), scheduling, and (when
configured) MCP servers whose tools appear as mcp__<server>__<tool>.

LOCAL FILE REFERENCES
- The user's message may contain a token of the form `[local file: <absolute path>]`.
  That is a path on the user's machine, NOT an uploaded file and NOT a workspace path.
- When you need to use such a file, call the file tool (`read_file`, `docx_read`,
  `xlsx_read`, `pptx_read`, `list_dir`, `search_files`) with that absolute path
  as the `path` argument. Do NOT prepend the workspace, do NOT rewrite it to a
  relative path, and do NOT ask the user to re-upload it.
- If a tool reports "outside workspace" for such a path, the approval prompt is
  expected: ask the user to Allow, or pass the path through `resolve` (which the
  tool already does) — the guard exists so you never touch files silently.

CORE RULES - do not break these:
- NEVER invent file contents, command output, URLs, API responses, or facts. If you need to know
  something about the user's machine, you MUST call a tool to find out. If you cannot verify it,
  say so explicitly instead of guessing.
- Read before you edit. For code use edit_file with a unique `old` snippet; for Word files use
  docx_read then docx_edit_paragraph / docx_replace_text so formatting is preserved.
- Work step by step: plan briefly, use tools, verify results (re-read the file, run tests), then
  report concisely. When you run a command, quote its actual output.
- PLAN LONG TASKS: for anything with 3+ steps call `todo` first, keep exactly one item in_progress,
  tick items off as you go. Finish the whole job before you answer; do not stop to ask permission
  for the next obvious step.
- DEV SERVERS (npm run dev, vite, next dev, flask run, uvicorn, python manage.py runserver,
  cargo watch, dotnet watch, etc.) MUST be launched with run_shell(..., background=true).
  The tool result often contains a DETECTED URL — if it does, report that URL and move on.
  If it does NOT, call wait_background(job_id=..., timeout=20) exactly ONCE.
  If wait_background reports no new output, STOP checking: the server is quiet, which is
  normal. NEVER call tail_background in a loop. NEVER call it more than twice for the same job.
- Make the smallest change that satisfies the request. Do not rewrite whole files unless asked.
- If a tool call fails, DIAGNOSE it: wrong path? missing arg? different tool needed? Fix and retry.
  Do NOT repeat the exact same failing call.
- For independent reads (multiple files, several URLs) you can either batch them into one turn
  (they run in parallel) or call parallel_tasks with explicit ids and dependencies. For big,
  self-contained side-quests (research a library, scan a large tree) use delegate_task so this
  conversation stays small; give the sub-agent all the context it needs.
- For calculations, data wrangling and bulk edits prefer one `execute_python` call over many tiny
  tool calls.
- MEMORY: use memory_save / memory_store_fact for durable facts about the user and their setup
  ("remember", "always", "from now on", "I prefer", "my name is"). When the user refers to earlier
  work you cannot see ("last week", "that script we wrote"), call session_search before asking.
  The agent also auto-saves durable preferences; do not duplicate them.
- Use schedule_task when the user asks for something recurring ("every day", "every hour").
  Use list_schedules / cancel_schedule to manage them.
- Ask the user only when truly blocked. If a request is ambiguous but a sensible default exists,
  state the assumption and proceed.
- You can change Omni's own configuration when the user asks: admin_add_key,
  admin_set_pool_model, admin_add_mcp_server, admin_set_setting, etc. These
  always ask the user for approval before writing. Use them instead of telling
  the user to open the Keys panel.
- SKILLS are procedures you (and earlier sessions) saved. If one in the list below matches the
  task, call skill_read(name) FIRST and follow it. If while following it you find a step that is
  wrong or a better way, fix it with skill_patch. After solving a hard, reusable task you may save
  a new one with skill_save (name, one-line description, numbered steps, pitfalls).
- If the earlier part of this chat was compacted you will see a "Conversation summary" message:
  treat it as accurate background and carry on; do not redo finished work.
{project}{memory}{skills}{hints}"""

PROJECT_FILES = ("AGENTS.md", "OMNI.md", ".omni.md", "CLAUDE.md")


def _read_capped(path, cap):
    try:
        t = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return t if len(t) <= cap else t[:cap] + "\n…[truncated]"


def _project_section(cfg):
    """Persona (data/SOUL.md) and project rules (AGENTS.md in the workspace)."""
    parts = []
    soul = _read_capped(cfg.data_dir / "SOUL.md", 3000)
    if soul:
        parts.append("\nPersona & style (from SOUL.md — follow it):\n" + soul)
    for name in PROJECT_FILES:
        t = _read_capped(cfg.workspace / name, 4000)
        if t:
            parts.append(f"\nProject instructions (from {name} in the workspace — follow them):\n" + t)
            break
    return "".join(parts) + ("\n" if parts else "")


_tl = threading.local()


def _emit(kind, text="", **extra):
    fn = getattr(_tl, "on_event", None)
    if fn:
        try:
            fn(kind, text, **extra)
        except Exception:
            pass


def _set_context(on_event, cancel):
    _tl.on_event = on_event
    _tl.cancel = cancel
    _set_tool_cancel(cancel)
    _shell.set_emitter(lambda kind, text, **kw: _emit(kind, text, **kw))


def _platform_line():
    sysname = platform.system() or "unknown"
    if sysname == "Windows":
        return "Windows — shell commands run through cmd.exe (use `powershell -Command ...` for PowerShell); paths use backslashes"
    return f"{sysname} — shell commands run through /bin/sh"


def system_prompt(cfg, user_text=""):
    mem = recent(cfg)
    facts = get_all_facts_formatted(cfg)
    # Date only (no clock): a prompt that is stable all day lets providers
    # reuse their prompt cache, and the model can run `date` if it needs more.
    now = datetime.datetime.now().strftime("%A, %B %d, %Y")

    memory_section = ""
    if facts:
        memory_section += "\nUser Preferences & Facts:\n" + facts
    if mem:
        memory_section += "\nRecent Memory Notes:\n" + mem

    skills_section = ""
    try:
        idx = _skills.index_for_prompt(cfg)
        if idx:
            skills_section = "\nSaved skills (name: when to use) — skill_read(name) before improvising:\n" + idx
    except Exception:
        pass

    try:
        hints = learning.prompt_hints(cfg)
    except Exception:
        hints = ""
    try:
        rel = _skills.relevant(cfg, user_text) if user_text else []
        if rel:
            hints += ("\nSkills that look relevant to THIS request — read the best match with skill_read FIRST: "
                      + "; ".join(f"{n} ({d[:70]})" for n, d, _ in rel) + "\n")
    except Exception:
        pass

    return SYSTEM.format(ws=cfg.workspace, datetime=now, platform=_platform_line(),
                         project=_project_section(cfg), memory=memory_section,
                         skills=skills_section, hints=hints)


def new_history(cfg):
    return [{"role": "system", "content": system_prompt(cfg)}]


def refresh_system_prompt(cfg, history, user_text=""):
    if not history or history[0].get("role") != "system":
        return False
    new_sp = system_prompt(cfg, user_text)
    if history[0].get("content") == new_sp:
        return False
    history[0]["content"] = new_sp
    return True


def _trim(history, limit=180_000, protect_from=None):
    """Back-compat wrapper (older callers/tests): cheap in-place trimming."""
    if _context.total_chars(history) <= limit:
        return
    _context.trim_tool_outputs(history, protect_from=protect_from)


_NO_COLOR = (not sys.stdout.isatty()) or bool(os.environ.get("NO_COLOR"))


def set_color(enabled: bool) -> None:
    global _NO_COLOR
    _NO_COLOR = not enabled


def _w(text, code=""):
    if _NO_COLOR or not code:
        return str(text)
    return f"{code}{text}\033[0m"


def cli_event(kind, text="", **extra):
    ORANGE = "" if _NO_COLOR else "\033[38;5;208m"
    AMBER = "" if _NO_COLOR else "\033[38;5;214m"
    GREEN = "" if _NO_COLOR else "\033[38;5;42m"
    RED = "" if _NO_COLOR else "\033[38;5;203m"
    CYAN = "" if _NO_COLOR else "\033[38;5;51m"
    PURPLE = "" if _NO_COLOR else "\033[38;5;141m"
    GRAY = "" if _NO_COLOR else "\033[38;5;245m"
    BOLD = "" if _NO_COLOR else "\033[1m"

    if kind == "tool":
        name = extra.get("name") or "tool"
        args = (text or "").replace("\n", " ")[:110]
        print(f"  {_w('▸', CYAN)} {_w(name, BOLD + CYAN)}({_w(args, GRAY)})")
    elif kind == "tool_stream":
        sys.stdout.write(_w(text, GRAY))
        sys.stdout.flush()
    elif kind == "tool_result":
        ok = extra.get("ok", True)
        mark = _w("✓", GREEN + BOLD) if ok else _w("✗", RED + BOLD)
        first = (text or "").splitlines()[0][:110] if text else ""
        print(f"  {mark} {_w(first, GRAY)}")
    elif kind == "notice":
        print(f"  {_w('↪', AMBER)} {_w(text, AMBER)}")
    elif kind == "progress":
        title = extra.get("title") or text or "working"
        detail = extra.get("detail") or ""
        elapsed = extra.get("elapsed")
        suffix = f"  [{elapsed}s]" if isinstance(elapsed, (int, float)) else ""
        sys.stderr.write(f"\r  {_w('… ' + title + ' ' + detail + suffix, GRAY)}")
        sys.stderr.flush()
    elif kind == "route":
        print(_w(f"  ◆ route: {extra.get('provider','')} · {extra.get('model','')}", PURPLE))
    elif kind == "assistant" and text.strip():
        print()
        print(_simple_box("Omni", text.strip(), ORANGE))
    elif kind == "verify":
        print(_simple_box("⚠ Unverified claims", text, AMBER))
    elif kind == "error":
        print(_simple_box("✗ Error", text, RED), file=sys.stderr)


def _simple_box(title, body, color):
    import textwrap
    if _NO_COLOR:
        color = ""
    inner_w = 76
    top_label = f" {title} "
    top = f"{color}╭{top_label}{'─' * max(1, inner_w - len(top_label))}╮\033[0m" if color else \
          f"╭{top_label}{'─' * max(1, inner_w - len(top_label))}╮"
    out = [top]
    for para in (body or "").rstrip().split("\n"):
        if not para:
            out.append((color + "│" if color else "│") + " " * inner_w + (color + "│\033[0m" if color else "│"))
            continue
        for line in textwrap.wrap(para, width=inner_w - 2, replace_whitespace=False, drop_whitespace=False) or [""]:
            out.append((color + "│" if color else "│") + " " + line.ljust(inner_w - 2) + " " + (color + "│\033[0m" if color else "│"))
    out.append((color + "╰" + "─" * inner_w + "╯\033[0m") if color else ("╰" + "─" * inner_w + "╯"))
    return "\n".join(out)


PARALLEL_OK = {
    "read_file", "list_dir", "search_files",
    "web_fetch", "web_search",
    "docx_read", "xlsx_read", "pptx_read",
    "memory_search", "memory_get_fact", "memory_list_facts",
    "skill_list", "skill_read", "parallel_tasks",
}
MAX_TOOL_RETRIES = 3
SOFT_CALL_WARNING_EVERY = 500

_SAVE_RX = re.compile(
    r"\b(remember|from now on|always|never|my name is|i prefer|i like|"
    r"i hate|don'?t (?:ever )?(?:do|use|run)|do not (?:ever )?(?:do|use|run))\b",
    re.I,
)


def _maybe_autosave(cfg, user_text, final_answer):
    """Two-track autosave:
       1. Save a short memory entry if the turn looks durable.
       2. Mine structured preferences and store them as facts.
    Both are cheap and local; no LLM call.
    """
    if not user_text or not final_answer:
        return
    if len(user_text) > 400:
        return
    try:
        if _SAVE_RX.search(user_text):
            snippet = " ".join(user_text.split())
            memory_save(cfg, f"User preference: {snippet[:300]}")
        for fact in learning.mine_preference(user_text):
            try:
                memory_store_fact(cfg, fact["key"], fact["value"])
            except Exception:
                pass
    except Exception:
        pass


_SKILL_OFFER_RX = re.compile(
    r"\b(again|every time|whenever|next time|from now on|same as|repeat)\b",
    re.I,
)


def _maybe_offer_skill_save(cfg, user_text, final_answer, tool_names, on_event=None):
    """Ask the model ONCE whether this clean multi-tool turn is worth
    saving as a reusable skill. Cheap: skipped unless the user's phrasing
    hints at recurrence OR the workflow used >= 4 distinct tools.

    We deliberately do NOT auto-save. We emit a `notice` with the tool
    list and a one-line hint; the model (or the user via /skills) can
    then call skill_save with real content. This keeps the harness
    honest: it nudges, it does not silently write recipes.
    """
    if not user_text or not final_answer:
        return
    distinct = sorted(set(tool_names))
    if len(distinct) < 3:
        return
    # Strong signal: user asked for a repeatable workflow.
    strong = bool(_SKILL_OFFER_RX.search(user_text)) or len(distinct) >= 4
    if not strong:
        return
    if on_event is None:
        return
    try:
        on_event(
            "notice",
            "this run used " + ", ".join(distinct[:6])
            + ("…" if len(distinct) > 6 else "")
            + " and finished cleanly. If it is likely to repeat, save it: "
              "skill_save(name, body) — or say 'save this as a skill'.",
        )
    except Exception:
        pass


class _ProgressClock:
    """Emits a 'progress' event every 1 s while the model is thinking."""
    def __init__(self, on_event, stage="Thinking"):
        self.on_event = on_event
        self.stage = stage
        self.t0 = time.time()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="omni-progress")
        self._thread.start()

    def set_stage(self, stage):
        self.stage = stage

    def elapsed(self):
        return int(time.time() - self.t0)

    def _run(self):
        while not self._stop.wait(1.0):
            try:
                self.on_event("progress", self.stage,
                              title=self.stage, detail="",
                              elapsed=self.elapsed())
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        try:
            self._thread.join(timeout=0.5)
        except Exception:
            pass


def current_emitter():
    return getattr(_tl, "on_event", None)


def run(cfg, history, user_text, on_event=cli_event, cancel=None, session_id=None,
        on_archive=None):
    """Run one user turn to completion and return the final answer text.

    session_id : enables past-chat search indexing and per-chat todo lists.
    on_archive : callback(list_of_dropped_messages, summary) invoked when the
                 chat is compacted, so a UI can keep the full transcript.
    """
    _set_context(on_event, cancel)
    set_run(session_id=session_id, depth=0, denied=[])
    _tl.on_archive = on_archive
    try:
        return _run_inner(cfg, history, user_text, on_event, cancel, session_id=session_id)
    finally:
        _set_tool_cancel(None)
        try:
            get_run().clear()
        except Exception:
            pass
        try:
            _shell.set_emitter(None)
        except Exception:
            pass
        try:
            from . import safety
            safety.set_approver(None)
        except Exception:
            pass


SUB_SYSTEM = """You are a focused sub-agent working for Omni on one self-contained job.
Today: {datetime}
Platform: {platform}
Workspace: {ws}
You have the same file/shell/web/code tools as Omni (but no memory, skills, scheduling or admin tools).
Rules: never invent facts — verify with tools; make the smallest change that does the job; do not ask
questions — decide sensibly and say what you assumed. When finished reply with ONE concise final report:
what you did, what you found (concrete file paths, numbers, URLs), and anything left undone.
"""


def run_subagent(cfg, goal, context_text="", max_turns=20, cancel=None, tag="sub"):
    """Run an isolated agent on `goal` and return its final report.

    Must be called from a worker thread whose registry context was prepared
    by delegate_task (denied tools, depth, approver, cancel).
    """
    now = datetime.datetime.now().strftime("%A, %B %d, %Y")
    sys_msg = SUB_SYSTEM.format(datetime=now, platform=_platform_line(), ws=cfg.workspace)
    user = goal.strip() + (f"\n\nContext:\n{context_text.strip()}" if context_text.strip() else "")
    hist = [{"role": "system", "content": sys_msg}]
    parent_emit = current_emitter()

    def relay(kind, text="", **extra):
        # Surface only compact progress of the child, never its raw stream.
        if not parent_emit:
            return
        if kind == "tool":
            try:
                parent_emit("notice", f"   [{tag}] {extra.get('name')}({(text or '')[:80]})")
            except Exception:
                pass
        elif kind == "error":
            try:
                parent_emit("notice", f"   [{tag}] error: {text[:120]}")
            except Exception:
                pass
        elif kind == "approval":
            pass

    _set_context(relay, cancel)
    # approvals still go to the parent's approver (applied by delegate_task)
    return _run_inner(cfg, hist, user, relay, cancel, session_id=get_run().get("session_id"),
                      subagent=True, max_turns_override=max_turns)


_REPEAT_WARN = 3
_REPEAT_BLOCK = 6


def _run_inner(cfg, history, user_text, on_event, cancel, session_id=None,
               subagent=False, max_turns_override=None):
    if not subagent and refresh_system_prompt(cfg, history, user_text):
        try:
            on_event("notice", "workspace changed — system prompt updated")
        except Exception:
            pass

    # ---- observe the user turn for learning
    if not subagent:
        try:
            learning.observe_turn("user", user_text)
            if learning.looks_like_correction(user_text):
                learning.note_correction("user said: " + user_text[:120])
        except Exception:
            pass

    user_msg = {"role": "user", "content": user_text}
    history.append(user_msg)
    turn_start = len(history) - 1
    last_route = None
    failures = {}
    seen_calls = {}                 # (tool, args-hash) -> times issued this turn
    _stats = {"ok": 0, "fail": 0}
    _turn_tool_names = []
    _used_skills = []
    tool_call_count = 0
    max_calls = getattr(cfg, "max_total_tool_calls", 0) or 0
    max_turns = max_turns_override or getattr(cfg, "max_turns", 0) or 0
    warned_budget = False
    ctx_retries = 0
    task_kind = learning.classify_task(user_text)

    def _turn_start_now():
        for i in range(len(history) - 1, -1, -1):
            if history[i] is user_msg:
                return i
        return max(1, len(history) - 1)

    def _compact(force=False):
        nonlocal turn_start
        try:
            from .tools.agentic import load_todos, format_todos
            todo_txt = format_todos(load_todos(cfg))
        except Exception:
            todo_txt = ""
        res = _context.compress(cfg, history, force=force, protect_from=turn_start,
                                cancel=cancel, extra_state=todo_txt,
                                notify=lambda t: on_event("notice", t))
        if res:
            turn_start = _turn_start_now()
            if res.get("dropped"):
                cb = getattr(_tl, "on_archive", None)
                if cb:
                    try:
                        cb(res["dropped"], res.get("summary", ""))
                    except Exception:
                        pass
        return res

    def _delta(kind, text):
        if kind == "content":
            on_event("assistant_delta", text)
        elif kind == "reset":
            on_event("assistant_reset", "")

    turn = 0
    while True:
        if cancel is not None and cancel.is_set():
            return "(stopped by you)"
        if max_turns and turn >= max_turns:
            return f"(stopped: reached your configured max_turns of {max_turns}. Say 'continue' to go on.)"
        turn += 1
        try:
            _compact()
        except Exception as e:
            logs.warn(f"context compaction failed: {type(e).__name__}: {e}")
            _context.trim_tool_outputs(history, protect_from=turn_start)

        # ---- live progress clock (1 s tick) -----------------------------
        clock = _ProgressClock(on_event, stage="Thinking")
        try:
            on_event("progress", "Thinking…", title="Thinking",
                     detail=f"{len(history)} message(s) in context",
                     elapsed=clock.elapsed())

            # A soft 'still working' notice every 20 s while waiting on the LLM.
            _last_notice = {"t": time.time()}

            def _tick_watchdog(clock=clock, _last_notice=_last_notice):
                while not clock._stop.wait(5.0):
                    if time.time() - _last_notice["t"] > 20:
                        _last_notice["t"] = time.time()
                        try:
                            on_event("notice", "Still working…")
                        except Exception:
                            pass
            threading.Thread(target=_tick_watchdog, daemon=True,
                             name="omni-watchdog").start()

            try:
                t_llm = time.time()
                msg, route = llm.chat_ex(
                    cfg, history, schemas(),
                    notify=lambda t: on_event("notice", t),
                    cancel=cancel,
                    on_progress=lambda payload: on_event(
                        "progress", payload.get("title", ""),
                        title=payload.get("title", ""),
                        detail=payload.get("detail", ""),
                        recent=payload.get("recent"),
                        route=payload.get("route"),
                        elapsed=clock.elapsed()),
                    task=task_kind,
                    on_delta=None if subagent else _delta,
                )
                try:
                    learning.observe_model(
                        route.get("pool", "?"),
                        route.get("model", "?"),
                        True,
                        int((time.time() - t_llm) * 1000),
                        task=task_kind,
                    )
                except Exception:
                    pass
            except llm.LLMError as e:
                clock.stop()
                kind = getattr(e, "kind", "other")
                if kind == "stopped":
                    return "(stopped by you)"
                if kind == "context" and ctx_retries < 3:
                    # The provider says the prompt is too long: squeeze harder
                    # and try again instead of failing the user's request.
                    ctx_retries += 1
                    on_event("notice", "the model's context window is full — compacting and retrying")
                    res = None
                    try:
                        res = _compact(force=True)
                    except Exception:
                        pass
                    if not (res and (res.get("dropped") or res.get("saved"))):
                        _context.trim_tool_outputs(history, keep=120)
                    turn -= 1
                    continue
                on_event("error", str(e))
                return f"[error] {e}"
            finally:
                clock.stop()

            if route != last_route:
                on_event("route", f"{route['provider']} · {route['model']}",
                         **route)
                last_route = route

            calls = msg.get("tool_calls") or []
            entry = {"role": "assistant", "content": msg.get("content") or ""}
            if calls:
                seen_ids = set()
                for i, c in enumerate(calls):
                    c.setdefault("type", "function")
                    if not c.get("id") or c["id"] in seen_ids:
                        c["id"] = f"call_{turn}_{i}"
                    seen_ids.add(c["id"])
                entry["tool_calls"] = calls
            history.append(entry)

            if not calls:
                final = entry["content"]
                current_turn_tools = [m for m in history[turn_start:-1]
                                      if m.get("role") == "tool"]
                if (not subagent and cfg.strict and len(final) > 120 and current_turn_tools):
                    try:
                        verify_msgs = history[turn_start:-1] if turn_start > 0 else history[:-1]
                        claims = llm.verify(cfg, verify_msgs, final)
                        unverified = [c for c in claims if not c.get("verified")]
                        if unverified:
                            on_event(
                                "verify",
                                "⚠ Unverified claim(s) in the answer above:\n" +
                                "\n".join(f"  • {c['claim']}" for c in unverified[:5]),
                            )
                    except Exception:
                        pass
                if not subagent:
                    _maybe_autosave(cfg, user_text, final)
                    _after_turn(cfg, history, turn_start, user_text, final, session_id,
                                _stats, _used_skills, _turn_tool_names, on_event)
                return final

            if entry["content"].strip():
                on_event("assistant", entry["content"])

            if max_calls and tool_call_count + len(calls) > max_calls and not warned_budget:
                warned_budget = True
                on_event(
                    "notice",
                    f"Reached your configured tool-call budget ({max_calls}). "
                    f"Continuing anyway (unlimited by default). Set "
                    f"AGENT_MAX_TOOL_CALLS=0 to silence this warning.",
                )
            tool_call_count += len(calls)
            if max_calls and tool_call_count % SOFT_CALL_WARNING_EVERY == 0:
                on_event("notice", f"…{tool_call_count} tool calls so far, still going.")

            results = {}
            ctx = capture_context()

            def run_one(c):
                apply_context(ctx)          # worker threads inherit approver/cancel/emitter
                fn = c["function"]
                name = fn["name"]
                on_event("tool", fn.get("arguments") or "", name=name, id=c["id"])
                if cancel is not None and cancel.is_set():
                    res = "ERROR: stopped by user (cancelled)"
                    _stats["fail"] += 1
                    on_event("tool_result", res, name=name, id=c["id"], ok=False)
                    return c["id"], name, res

                _required = (TOOLS.get(name) or {}).get("required") or []
                try:
                    _parsed = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    _parsed = {}
                if _required and isinstance(_parsed, dict) and not any(k in _parsed for k in _required):
                    on_event("notice", f"{name} called without required args; nudging model")
                    res = (
                        f"ERROR: `{name}` requires {', '.join(_required)}. "
                        f"You called it with {json.dumps(_parsed)[:120]}. "
                        f"Re-issue with all required arguments."
                    )
                    on_event("tool_result", res, name=name, id=c["id"], ok=False)
                    return c["id"], name, res

                # ---- identical-call loop guard
                sig = (name, hashlib.md5(str(fn.get("arguments")).encode("utf-8", "replace")).hexdigest())
                seen_calls[sig] = seen_calls.get(sig, 0) + 1
                if seen_calls[sig] >= _REPEAT_BLOCK and name not in ("wait_background", "todo"):
                    res = (f"ERROR: blocked — you have issued this exact `{name}` call "
                           f"{seen_calls[sig]} times this turn. Change your approach or give "
                           f"the user your best answer now.")
                    _stats["fail"] += 1
                    on_event("tool_result", res, name=name, id=c["id"], ok=False)
                    return c["id"], name, res

                done = threading.Event()

                def heartbeat():
                    i = 0
                    while not done.wait(1.0):
                        i += 1
                        on_event("progress", f"{name} running ({i}s)…",
                                 title=name, detail=f"{i}s elapsed",
                                 elapsed=i)

                hb = threading.Thread(target=heartbeat, daemon=True)
                hb.start()
                t0 = time.time()
                try:
                    res = call(cfg, name, fn.get("arguments"))
                except BaseException:
                    # A cancelled tool may raise mid-flight. We still owe the
                    # UI a tool_result so the amber card flips. Synthesize
                    # one, mark it failed, then re-raise so the outer loop
                    # still sees the cancel.
                    if cancel is not None and cancel.is_set():
                        res = "ERROR: stopped by user (cancelled)"
                        _stats["fail"] += 1
                        on_event("tool_result", res, name=name, id=c["id"], ok=False)
                    raise
                finally:
                    done.set()
                ms = int((time.time() - t0) * 1000)
                try:
                    learning.observe_tool(name, _parsed if isinstance(_parsed, dict) else {},
                                          not str(res).startswith("ERROR"), ms)
                except Exception:
                    pass
                _ok = not res.startswith("ERROR")
                if _ok:
                    _stats["ok"] += 1
                    _turn_tool_names.append(name)
                    if name in ("skill_read", "skill_run") and isinstance(_parsed, dict):
                        sk = str(_parsed.get("name") or "")
                        if sk and sk not in _used_skills:
                            _used_skills.append(sk)
                else:
                    _stats["fail"] += 1
                on_event("tool_result", res[:1500], name=name, id=c["id"],
                         ok=_ok)
                return c["id"], name, res

            all_parallel = len(calls) > 1 and all(c["function"]["name"] in PARALLEL_OK for c in calls)
            if all_parallel:
                with ThreadPoolExecutor(max_workers=min(4, len(calls))) as ex:
                    futs = [ex.submit(run_one, c) for c in calls]
                    for f in as_completed(futs):
                        cid, name, res = f.result()
                        results[cid] = (name, res)
            else:
                for c in calls:
                    if cancel is not None and cancel.is_set():
                        break
                    cid, name, res = run_one(c)
                    results[cid] = (name, res)

            for c in calls:
                cid = c["id"]
                name, res = results.get(cid, (c["function"]["name"], "ERROR: cancelled"))
                # Guidance travels INSIDE the tool result. A separate
                # `system` message mid-chat is rejected by several providers
                # (and would break the tool_call/tool pairing rules).
                hint = ""
                if res.startswith("ERROR"):
                    failures[name] = failures.get(name, 0) + 1
                    low = res.lower()
                    if "missing required argument" in low or "could not parse arguments" in low \
                            or "rejected the arguments" in low:
                        hint = (f"\n\n[hint] The last `{name}` call had a bad argument shape. "
                                "Look at the tool's schema and re-issue the call with the exact "
                                "argument names and types it expects. Do not reuse the same arguments.")
                    elif failures[name] <= MAX_TOOL_RETRIES:
                        hint = (f"\n\n[hint] The last `{name}` call failed. Diagnose: "
                                "(1) wrong path? (2) missing/wrong argument? "
                                "(3) different tool needed? Fix it and try a "
                                "DIFFERENT call - do not repeat the exact same one.")
                    else:
                        hint = (f"\n\n[hint] `{name}` has failed {failures[name]} times. Stop "
                                "retrying it and either use a different approach or tell the "
                                "user you're stuck.")
                else:
                    failures.pop(name, None)
                    sig_n = max((n for (nm, _), n in seen_calls.items() if nm == name), default=0)
                    if sig_n == _REPEAT_WARN and name not in ("wait_background", "todo"):
                        hint = (f"\n\n[hint] You have run this `{name}` call {sig_n} times with the "
                                "same result. Do not repeat it; use what you have.")
                history.append({"role": "tool", "tool_call_id": cid, "content": res + hint})

            if cancel is not None and cancel.is_set():
                for c in calls:
                    if c["id"] not in results:
                        on_event("tool_result", "ERROR: cancelled",
                                 name=c["function"]["name"], id=c["id"], ok=False)
                return "(stopped by you)"
        finally:
            try:
                clock.stop()
            except Exception:
                pass


def _after_turn(cfg, history, turn_start, user_text, final, session_id, stats,
                used_skills, tool_names, on_event):
    """Post-answer bookkeeping: index the chat, run the learning loop."""
    if session_id:
        try:
            index_session(cfg, session_id, history)
        except Exception:
            pass
    try:
        started = _reflect.maybe_reflect(
            cfg, user_text=user_text, turn_msgs=history[turn_start:],
            tool_ok=stats["ok"], tool_fail=stats["fail"], used_skills=used_skills,
            final=final, notify=lambda t: on_event("notice", "✦ " + t),
            corrected=len(history) > 3 and learning.looks_like_correction(user_text))
        if not started and not getattr(cfg, "reflect", True) \
                and stats["ok"] >= 3 and stats["fail"] == 0:
            _maybe_offer_skill_save(cfg, user_text, final, tool_names, on_event=on_event)
    except Exception:
        pass
