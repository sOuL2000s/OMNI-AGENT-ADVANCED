# agent/usage.py
"""Usage ledger shared by the agent loop and the gateway.

Every upstream call (success or failure) is recorded with the pool, key,
model, latency and token counts the provider reported. The dashboard,
`/usage` and the gateway's `/v1/usage` read from here.

Storage is one small JSON file, written at most every few seconds; the most
recent requests are kept in a ring buffer for the live log.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path

_LOCK = threading.RLock()
_PATH: Path | None = None
_TOTALS: dict = {}        # "pool|key|model" -> counters
_DAILY: dict = {}         # "YYYY-MM-DD" -> {"req","ok","tokens"}
_RECENT: deque = deque(maxlen=300)
_DIRTY = False
_LAST_SAVE = 0.0
_tl = threading.local()


def configure(data_dir) -> None:
    global _PATH, _TOTALS, _DAILY
    if data_dir is None:
        return
    _PATH = Path(data_dir) / "usage.json"
    try:
        if _PATH.exists():
            raw = json.loads(_PATH.read_text(encoding="utf-8-sig"))
            with _LOCK:
                _TOTALS = raw.get("totals", {}) or {}
                _DAILY = raw.get("daily", {}) or {}
                for r in (raw.get("recent") or [])[-300:]:
                    _RECENT.append(r)
    except Exception:
        pass


def set_source(name: str | None) -> None:
    """Tag calls made from this thread ('agent' | 'gateway' | 'reflect' ...)."""
    _tl.source = name


def get_source() -> str:
    return getattr(_tl, "source", None) or "agent"


def _save(force=False) -> None:
    global _DIRTY, _LAST_SAVE
    if _PATH is None:
        return
    now = time.time()
    with _LOCK:
        _DIRTY = True
        if not force and now - _LAST_SAVE < 3.0:
            return
        try:
            tmp = _PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"totals": _TOTALS, "daily": _DAILY,
                                       "recent": list(_RECENT)[-120:]}, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, _PATH)
            _DIRTY = False
            _LAST_SAVE = now
        except OSError:
            pass


def flush() -> None:
    _save(force=True)


def record(pool, key, model, ok, ms=0, usage=None, kind="", source=None, note="") -> None:
    usage = usage or {}
    pt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    ct = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    k = f"{pool}|{key}|{model}"
    day = time.strftime("%Y-%m-%d")
    with _LOCK:
        e = _TOTALS.setdefault(k, {"pool": pool, "key": key, "model": model, "req": 0, "ok": 0,
                                   "fail": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                   "ms_total": 0, "last_at": 0, "last_error": ""})
        e["req"] += 1
        if ok:
            e["ok"] += 1
            e["ms_total"] += int(ms)
        else:
            e["fail"] += 1
            e["last_error"] = f"{kind}: {note}"[:160]
        e["prompt_tokens"] += pt
        e["completion_tokens"] += ct
        e["last_at"] = int(time.time())
        d = _DAILY.setdefault(day, {"req": 0, "ok": 0, "tokens": 0})
        d["req"] += 1
        d["ok"] += 1 if ok else 0
        d["tokens"] += pt + ct
        if len(_DAILY) > 60:
            for old in sorted(_DAILY)[:-45]:
                _DAILY.pop(old, None)
        if len(_TOTALS) > 400:
            for old in sorted(_TOTALS, key=lambda x: _TOTALS[x].get("last_at", 0))[:50]:
                _TOTALS.pop(old, None)
        _RECENT.append({"t": int(time.time()), "pool": pool, "key": key, "model": model,
                        "ok": bool(ok), "ms": int(ms), "pt": pt, "ct": ct, "kind": kind,
                        "source": source or get_source(), "note": (note or "")[:120]})
    _save()


def snapshot(recent=60) -> dict:
    with _LOCK:
        rows = []
        for e in _TOTALS.values():
            r = dict(e)
            r["avg_ms"] = int(e["ms_total"] / e["ok"]) if e.get("ok") else 0
            rows.append(r)
        rows.sort(key=lambda r: r.get("last_at", 0), reverse=True)
        tot = {"req": sum(r["req"] for r in rows), "ok": sum(r["ok"] for r in rows),
               "fail": sum(r["fail"] for r in rows),
               "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
               "completion_tokens": sum(r["completion_tokens"] for r in rows)}
        today = _DAILY.get(time.strftime("%Y-%m-%d"), {"req": 0, "ok": 0, "tokens": 0})
        days = [{"day": d, **_DAILY[d]} for d in sorted(_DAILY)[-14:]]
        return {"totals": tot, "today": today, "days": days, "rows": rows,
                "recent": list(_RECENT)[-recent:][::-1]}


def reset() -> None:
    with _LOCK:
        _TOTALS.clear()
        _DAILY.clear()
        _RECENT.clear()
    _save(force=True)
