# agent/tools/automation.py
"""Automation tools: schedule_task, list_schedules, cancel_schedule."""
from .registry import tool
from .. import scheduler, learning
from ..safety import confirm


@tool(
    "classify_task",
    "Classify a user request into a coarse task bucket (chat, code-edit, "
    "code-read, shell, file-ops, research, office). Useful when the user "
    "asks 'which model are you using for this?' or when you want to explain "
    "your own routing. Read-only.",
    {"text": {"type": "string"}},
    ["text"],
)
def classify_task(cfg, text):
    return learning.classify_task(text or "")


@tool(
    "schedule_task",
    "Schedule a natural-language prompt to run later or repeatedly. Give ONE of: "
    "`cron` (5-field local-time cron, e.g. '0 9 * * mon-fri', or @daily/@hourly), "
    "`every_seconds` (>=30), or `run_at` (local time 'YYYY-MM-DD HH:MM' for a one-off). "
    "Survives restarts. Asks for approval.",
    {"name": {"type": "string"},
     "prompt": {"type": "string", "description": "self-contained instruction; the job starts with no chat context"},
     "cron": {"type": "string"},
     "every_seconds": {"type": "integer"},
     "run_at": {"type": "string"},
     "first_delay_seconds": {"type": "integer"}},
    ["name", "prompt"],
)
def schedule_task(cfg, name, prompt, cron="", every_seconds=0, run_at="", first_delay_seconds=0):
    import time as _t
    ra = 0.0
    if run_at:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                ra = _t.mktime(_t.strptime(run_at.strip(), fmt))
                break
            except ValueError:
                pass
        if not ra:
            return "ERROR: run_at must look like 2026-12-31 18:30 (local time)."
        if ra <= _t.time():
            return "ERROR: run_at is in the past."
    try:
        if cron:
            scheduler.next_cron(cron, _t.time())
        elif not ra and int(every_seconds or 0) < 30:
            return "ERROR: give `cron`, `every_seconds` (>=30) or `run_at`."
    except ValueError as e:
        return f"ERROR: {e}"
    when = cron or run_at or f"every {every_seconds}s"
    confirm(cfg, f"Schedule '{name}' ({when}): {prompt[:200]}", tool="schedule_task")
    job = scheduler.add(name, prompt, int(every_seconds or 0), int(first_delay_seconds or 0), cron, ra)
    return (f"Scheduled '{job['name']}' (id {job['id']}), {scheduler.describe(job)}. "
            f"Next run in ~{max(0, int(job['next_at'] - _t.time()))}s. "
            f"Use cancel_schedule(id) to remove it.")


@tool(
    "list_schedules",
    "List every scheduled task with its next run time, last status and last output.",
    {},
    [],
)
def list_schedules(cfg):
    jobs = scheduler.list_jobs()
    if not jobs:
        return "No scheduled jobs."
    import time as _t
    lines = []
    for j in jobs:
        nxt = max(0, int(j.get("next_at", 0) - _t.time()))
        lines.append(
            f"{j['id']}  {j['name']}  {scheduler.describe(j)}  next in {nxt}s  "
            f"runs={j.get('runs', 0)}  last={j.get('last_status') or 'never'}"
            + (f"\n    last output: {j['last_output'][:200]}" if j.get("last_output") else "")
        )
    return "\n".join(lines)


@tool(
    "cancel_schedule",
    "Cancel a scheduled recurring task by id. Asks for approval.",
    {"id": {"type": "string"}},
    ["id"],
)
def cancel_schedule(cfg, id):
    confirm(cfg, f"Cancel scheduled job {id}", tool="cancel_schedule")
    return scheduler.remove(id)


@tool(
    "note_correction",
    "Record that the previous answer was wrong or rejected. Use this when "
    "the user says 'no', 'wrong', 'not that', or corrects you, so the agent "
    "learns the shape of what failed. Does not ask.",
    {"reason": {"type": "string"}},
    ["reason"],
)
def note_correction(cfg, reason):
    learning.note_correction(reason)
    return "correction recorded"