# agent/reflect.py
"""The learning loop: after a hard task, look back and keep what is worth keeping.

This is the part that makes the harness get better with use (the idea behind
Hermes' "closed learning loop"), implemented conservatively and locally:

  * It runs ONLY after a successful turn that used enough tools, or that
    followed a saved skill — never after small talk.
  * It runs in a background thread with a hard time limit, so it never
    delays the answer or wedges the chat.
  * One model call returns strict JSON:
        {"memories": [...], "skill_create": {...}|null, "skill_update": {...}|null}
  * Everything is validated before it is written; every overwritten skill is
    archived (`skill_rollback` undoes it); auto-created skills are tagged
    `source: auto` so they are visible and deletable in the UI.
  * Hand-written skills (`source: user`) are never replaced by a *create*;
    an *update* of them is only accepted when it stays close in size.

Disable with AGENT_REFLECT=0 or the /reflect off command.
"""
from __future__ import annotations

import json
import re
import threading
import time

from . import context as _ctx, learnlog, llm, logs, usage

MIN_TOOLS = 4              # successful tool calls before a skill may be proposed
MIN_INTERVAL = 90.0        # seconds between reflections
TIME_LIMIT = 100.0         # hard cap for one reflection
_last = {"t": 0.0}
_lock = threading.Lock()

_SYSTEM = """You are the reflection step of an autonomous assistant. You are shown ONE finished task.
Decide what, if anything, is worth remembering for the future. Most tasks teach nothing: then return empty values.

Return ONLY a JSON object:
{
 "memories": ["..."],            // 0-3 durable facts about the USER or their environment/preferences
 "lessons": ["..."],             // 0-2 short, reusable lessons from things that FAILED then worked (tool quirks,
                                 // commands that need a flag on this machine, paths, API gotchas)
 "skill_create": null | {"name": "kebab-case", "description": "one line: when to use", "body": "markdown steps"},
 "skill_update": null | {"name": "existing-skill", "reason": "what was wrong", "body": "the full corrected body"}
}

Rules:
- memories: only stable facts the user stated or clearly implied (name, tools they use, project paths, conventions,
  preferences, corrections). Never secrets, passwords, API keys. Never one-off task details. Max 200 chars each.
- lessons: "what I would do differently next time" in one line, concrete and generalisable
  (e.g. "On this machine run tests with `python -m pytest`, plain `pytest` is not on PATH"). Only when a tool call
  failed and a different approach then succeeded, or the user corrected the assistant. Never secrets.
- skill_create: ONLY if the task needed several non-obvious steps, involved trial-and-error that you resolved, and is
  likely to recur. Write the body as a generalised, imperative recipe: numbered steps with the exact tools/commands,
  how to verify success, and the pitfalls hit. Do not hard-code one-off values; use placeholders. Do not duplicate an
  existing skill — if one covers it, use skill_update instead (or nothing).
- skill_update: ONLY if a skill listed under USED SKILLS was followed and the run showed it to be wrong, incomplete
  or improvable. Return the full corrected body, keeping what was right.
- When unsure, return nothing."""


def _jsonish(text: str):
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        # tolerate trailing commas
        try:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", m.group(0)))
        except ValueError:
            return None


def should_reflect(cfg, *, tool_ok, tool_fail, used_skills, final, corrected=False) -> bool:
    if not getattr(cfg, "reflect", True):
        return False
    if not final or str(final).startswith(("[error]", "(stopped")):
        return False
    # a user correction is always worth a look; a recovered failure is too
    return (tool_ok >= MIN_TOOLS or bool(used_skills) or corrected
            or (tool_fail >= 1 and tool_ok >= 2))


def maybe_reflect(cfg, *, user_text, turn_msgs, tool_ok, tool_fail, used_skills,
                  final, notify=None, corrected=False):
    """Fire-and-forget. Returns True if a reflection thread was started."""
    if not should_reflect(cfg, tool_ok=tool_ok, tool_fail=tool_fail,
                          used_skills=used_skills, final=final, corrected=corrected):
        return False
    with _lock:
        now = time.time()
        if now - _last["t"] < MIN_INTERVAL:
            return False
        _last["t"] = now
    t = threading.Thread(
        target=_run, name="omni-reflect", daemon=True,
        args=(cfg, user_text, list(turn_msgs), tool_ok, tool_fail, list(used_skills), final, notify))
    t.start()
    return True


def _run(cfg, user_text, turn_msgs, tool_ok, tool_fail, used_skills, final, notify):
    from .tools import skills as _sk
    from .tools import memory as _mem
    cancel = threading.Event()
    timer = threading.Timer(TIME_LIMIT, cancel.set)
    timer.daemon = True
    timer.start()
    usage.set_source("reflect")
    try:
        transcript = _ctx._render_for_summary(turn_msgs, per_msg=500, total=14_000)
        existing = _sk.index_for_prompt(cfg, max_items=60, max_chars=3000) or "(none)"
        used = []
        for n in used_skills:
            try:
                r = _sk._read(cfg, n)
            except ValueError:
                r = None
            if r:
                used.append(f"### {n} (source: {r[1].get('source', 'user')})\n{r[3][:3500]}")
        facts = ""
        try:
            facts = _mem.get_all_facts_formatted(cfg, max_chars=1200)
        except Exception:
            pass
        prompt = (
            f"USER REQUEST:\n{user_text[:1500]}\n\n"
            f"WORK LOG ({tool_ok} tool calls ok, {tool_fail} failed):\n{transcript}\n\n"
            f"FINAL ANSWER:\n{str(final)[:1500]}\n\n"
            f"EXISTING SKILLS:\n{existing}\n\n"
            f"USED SKILLS (full text):\n{chr(10).join(used) if used else '(none)'}\n\n"
            f"ALREADY-KNOWN FACTS:\n{facts or '(none)'}\n\nReturn the JSON now.")
        msg, _ = llm.chat_ex(cfg, [{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": prompt}],
                             tools=None, cancel=cancel, task="reflect",
                             notify=lambda *_: None)
        data = _jsonish(msg.get("content") or "")
        if not isinstance(data, dict):
            return
        _apply(cfg, data, tool_ok=tool_ok, used_skills=used_skills, notify=notify)
    except Exception as e:
        logs.info(f"reflect: skipped ({type(e).__name__}: {e})")
    finally:
        timer.cancel()
        usage.set_source(None)


def _apply(cfg, data, *, tool_ok, used_skills, notify):
    from .tools import skills as _sk
    from .tools import memory as _mem

    def say(text):
        logs.notice(f"reflect: {text}")
        if notify:
            try:
                notify(text)
            except Exception:
                pass

    # ---- memories
    saved = 0
    for m in (data.get("memories") or [])[:3]:
        if not isinstance(m, str):
            continue
        m = " ".join(m.split())
        if len(m) < 8 or len(m) > 240 or _looks_secret(m):
            continue
        try:
            if _mem.memory_save(cfg, m) == "saved":
                saved += 1
        except Exception:
            pass
    if saved:
        say(f"remembered {saved} new fact{'s' if saved != 1 else ''} about you")
        learnlog.record(cfg, "memory", f"remembered {saved} fact{'s' if saved != 1 else ''}: "
                        + "; ".join(str(m)[:80] for m in (data.get("memories") or [])[:saved]))

    # ---- lessons learned from failures / corrections
    lessons = 0
    for ls in (data.get("lessons") or [])[:2]:
        if not isinstance(ls, str):
            continue
        ls = " ".join(ls.split())
        if len(ls) < 12 or len(ls) > 240 or _looks_secret(ls):
            continue
        try:
            if _mem.memory_save(cfg, "Lesson: " + ls) == "saved":
                lessons += 1
                learnlog.record(cfg, "lesson", ls)
        except Exception:
            pass
    if lessons:
        say(f"noted {lessons} lesson{'s' if lessons != 1 else ''} for next time")

    # ---- skill creation
    sc = data.get("skill_create")
    if isinstance(sc, dict) and tool_ok >= MIN_TOOLS:
        name = _slug(sc.get("name"))
        body = str(sc.get("body") or "").strip()
        desc = " ".join(str(sc.get("description") or "").split())[:200]
        if name and desc and 120 <= len(body) <= 8000 and not _looks_secret(body):
            existing = None
            try:
                existing = _sk._read(cfg, name)
            except ValueError:
                pass
            if existing is None:
                try:
                    _sk.save_skill(cfg, name, body, description=desc, source="auto",
                                   allow_overwrite=False)
                    say(f"learned a new skill: {name} — {desc}")
                    learnlog.record(cfg, "skill_created", f"{name} — {desc}")
                except Exception as e:
                    logs.info(f"reflect: skill create failed: {e}")

    # ---- skill improvement
    su = data.get("skill_update")
    if isinstance(su, dict):
        name = _slug(su.get("name"))
        body = str(su.get("body") or "").strip()
        if name and name in used_skills and body and not _looks_secret(body):
            try:
                r = _sk._read(cfg, name)
            except ValueError:
                r = None
            if r:
                old_body = r[3]
                ratio = len(body) / max(1, len(old_body))
                limit_lo, limit_hi = (0.5, 2.0) if r[1].get("source") == "user" else (0.35, 3.0)
                if limit_lo <= ratio <= limit_hi and body.strip() != old_body.strip():
                    try:
                        _sk.save_skill(cfg, name, body, title=r[2],
                                       source=r[1].get("source") or "user")
                        why = " ".join(str(su.get("reason") or "").split())[:120]
                        say(f"improved skill {name}" + (f" ({why})" if why else "")
                            + " — previous version kept; undo with skill_rollback")
                        learnlog.record(cfg, "skill_improved", f"{name}" + (f": {why}" if why else ""))
                    except Exception as e:
                        logs.info(f"reflect: skill update failed: {e}")


_SECRET_RX = re.compile(
    r"(AIza[0-9A-Za-z_\-]{25,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|"
    r"(?i:password|passwd|secret|api[_ -]?key|token)\s*[:=]\s*\S{6,})")


def _looks_secret(text) -> bool:
    return bool(_SECRET_RX.search(text or ""))


def _slug(name) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", str(name or "").strip().lower()).strip("-.")
    return s[:64] if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", s or "") else ""
