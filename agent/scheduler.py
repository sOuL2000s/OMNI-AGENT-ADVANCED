# agent/scheduler.py
"""Durable, restart-safe scheduler for recurring agent tasks.

Jobs live in data/schedules.json and are executed by a daemon thread
started from config.load(). A job is:

    {"id": "abc123", "name": "daily-notes", "prompt": "...", "every": 86400,
     "next_at": 1712345678.0, "created_at": ..., "last_run": null,
     "last_status": null, "runs": 0}

The executor calls `loop.run(cfg, new_history, prompt)`. Auto-approve is
honored (if the process runs with AGENT_AUTO_APPROVE=1, jobs run
unattended). Otherwise approvals block until the 120 s timeout, which is
correct: an unattended schedule must not silently do dangerous things.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

from . import logs

_LOCK = threading.RLock()
_PATH: Path | None = None
_STOP = threading.Event()
_WORKER: threading.Thread | None = None
_jobs: dict[str, dict] = {}


def configure(data_dir: Path | None) -> None:
    global _PATH
    if data_dir is None:
        return
    _PATH = Path(data_dir) / "schedules.json"
    _load()


def _load() -> None:
    global _jobs
    if _PATH is None or not _PATH.exists():
        return
    try:
        raw = json.loads(_PATH.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            _jobs = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception as e:
        logs.warn(f"scheduler: could not load schedules: {e}")


def _save() -> None:
    if _PATH is None:
        return
    with _LOCK:
        try:
            tmp = _PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(_jobs, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, _PATH)
        except OSError as e:
            logs.warn(f"scheduler: could not save schedules: {e}")


# ---------------------------------------------------------------- cron
def _field(expr: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in expr.split(","):
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
            if step < 1:
                raise ValueError("bad step")
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = int(part)
            b = hi if step > 1 else a
        if a < lo or b > hi or a > b:
            raise ValueError(f"value out of range {lo}-{hi}")
        out.update(range(a, b + 1, step))
    return out


_ALIASES = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *",
            "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *",
            "@annually": "0 0 1 1 *"}
_DOW = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
_MON = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_cron(expr: str):
    """5-field cron (min hour dom mon dow; local time). Raises ValueError."""
    expr = _ALIASES.get((expr or "").strip().lower(), (expr or "").strip())
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("cron needs 5 fields: minute hour day-of-month month day-of-week")
    parts[3] = _MON_RX.sub(lambda m: str(_MON[m.group(0).lower()]), parts[3])
    parts[4] = _MON_RX.sub(lambda m: str(_DOW[m.group(0).lower()]) if m.group(0).lower() in _DOW else m.group(0), parts[4])
    parts[4] = _DOW_RX.sub(lambda m: str(_DOW[m.group(0).lower()]), parts[4])
    try:
        mi = _field(parts[0], 0, 59)
        ho = _field(parts[1], 0, 23)
        dom = _field(parts[2], 1, 31)
        mo = _field(parts[3], 1, 12)
        dw = _field(parts[4].replace("7", "0") if parts[4] == "7" else parts[4], 0, 7)
    except ValueError as e:
        raise ValueError(f"invalid cron '{expr}': {e}")
    dw = {d % 7 for d in dw}
    return mi, ho, dom, mo, dw, parts[2] != "*", parts[4] != "*"


import re as _re
_MON_RX = _re.compile(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b")
_DOW_RX = _re.compile(r"(?i)\b(sun|mon|tue|wed|thu|fri|sat)\b")


def next_cron(expr: str, after: float) -> float:
    """Next fire time strictly after `after` (epoch seconds, local time)."""
    mi, ho, dom, mo, dw, dom_set, dw_set = parse_cron(expr)
    t = time.localtime(after + 60)
    # start at the next whole minute
    ts = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, 0, 0, 0, -1))
    for _ in range(366 * 24 * 60 * 5):          # scan up to 5 years of minutes
        lt = time.localtime(ts)
        if lt.tm_mon not in mo:
            ts = time.mktime((lt.tm_year, lt.tm_mon + 1, 1, 0, 0, 0, 0, 0, -1)) if lt.tm_mon < 12 \
                else time.mktime((lt.tm_year + 1, 1, 1, 0, 0, 0, 0, 0, -1))
            continue
        dow = (lt.tm_wday + 1) % 7
        day_ok = ((lt.tm_mday in dom) or (dow in dw)) if (dom_set and dw_set) else \
            (lt.tm_mday in dom and dow in dw)
        if not day_ok:
            ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1))
            continue
        if lt.tm_hour not in ho:
            ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour + 1, 0, 0, 0, 0, -1))
            continue
        if lt.tm_min not in mi:
            ts += 60
            continue
        return ts
    raise ValueError("cron expression never fires")


def describe(j: dict) -> str:
    if j.get("cron"):
        return f"cron '{j['cron']}'"
    if j.get("once"):
        return "once"
    return f"every {j.get('every')}s"


def add(name: str, prompt: str, every: int = 0, first_delay: int = 0,
        cron: str = "", run_at: float = 0) -> dict:
    jid = uuid.uuid4().hex[:8]
    now = time.time()
    cron = (cron or "").strip()
    job = {"id": jid, "name": (name or "job")[:80], "prompt": prompt, "every": 0,
           "created_at": now, "last_run": None, "last_status": None, "runs": 0, "last_output": ""}
    if cron:
        job["cron"] = cron
        job["next_at"] = next_cron(cron, now)          # validates too
    elif run_at and float(run_at) > 0:
        job["once"] = True
        job["next_at"] = float(run_at)
    else:
        every = int(every or 0)
        if every < 30:
            raise ValueError("give every_seconds (>= 30), a cron expression, or a run_at time")
        job["every"] = every
        job["next_at"] = now + max(0, int(first_delay or 0))
    with _LOCK:
        _jobs[jid] = job
        _save()
    logs.notice(f"scheduler: added '{job['name']}' {describe(job)} (id {jid})")
    return job


def remove(jid: str) -> str:
    with _LOCK:
        j = _jobs.pop(jid, None)
        _save()
    return f"removed {jid}" if j else f"no job {jid}"


def list_jobs() -> list[dict]:
    with _LOCK:
        return sorted(_jobs.values(), key=lambda j: j.get("next_at", 0))


_RUNNING: set[str] = set()


def _run_job(cfg, j) -> None:
    from . import loop as _loop
    started = time.time()
    try:
        logs.notice(f"scheduler: running '{j['name']}'")
        # Nobody is watching: anything that needs approval is refused unless
        # auto-approve is on. (It used to wait on the terminal's keyboard.)
        from . import safety
        safety.set_approver(lambda action, tool=None: bool(getattr(cfg, "auto_approve", False)))
        final = _loop.run(cfg, _loop.new_history(cfg), j["prompt"], on_event=lambda *a, **k: None)
        status = "ok" if not str(final).startswith("[error]") else "error: " + str(final)[:200]
        out = str(final)[:4000]
        logs.info(f"scheduler: '{j['name']}' -> {out[:160]}")
    except Exception as e:
        status, out = f"error: {e}", ""
        logs.warn(f"scheduler: '{j['name']}' failed: {e}")
    with _LOCK:
        _RUNNING.discard(j["id"])
        if j["id"] not in _jobs:
            return
        j["last_run"], j["last_status"], j["last_output"] = started, status, out
        j["runs"] = int(j.get("runs") or 0) + 1
        if j.get("once"):
            _jobs.pop(j["id"], None)
        elif j.get("cron"):
            try:
                j["next_at"] = next_cron(j["cron"], time.time())
            except ValueError:
                _jobs.pop(j["id"], None)
        else:
            j["next_at"] = time.time() + int(j["every"])
        _save()


def _worker_loop(cfg) -> None:
    while not _STOP.wait(5):
        now = time.time()
        with _LOCK:
            due = [j for j in _jobs.values()
                   if j.get("next_at", now + 1) <= now and j["id"] not in _RUNNING]
            for j in due:
                _RUNNING.add(j["id"])
        for j in due:       # each job in its own thread: one slow job never delays the rest
            threading.Thread(target=_run_job, args=(cfg, j), daemon=True,
                             name=f"omni-job-{j['id']}").start()


def start_worker(cfg) -> None:
    global _WORKER
    with _LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _STOP.clear()
        _WORKER = threading.Thread(target=_worker_loop, args=(cfg,),
                                   daemon=True, name="omni-scheduler")
        _WORKER.start()


def stop_worker() -> None:
    _STOP.set()
    if _WORKER is not None:
        _WORKER.join(timeout=2.0)