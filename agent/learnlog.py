# agent/learnlog.py
"""A small append-only journal of what Omni has learned (shown in the UI's Insights tab).

One JSON object per line in data/learning_events.jsonl:
    {"t": 1700000000.0, "kind": "skill_created", "text": "…"}
Kept bounded (the newest MAX_LINES lines survive).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

MAX_LINES = 400
KINDS = ("skill_created", "skill_improved", "memory", "lesson", "correction")
_lock = threading.Lock()


def _path(cfg) -> Path:
    return Path(cfg.data_dir) / "learning_events.jsonl"


def record(cfg, kind: str, text: str) -> None:
    text = " ".join(str(text or "").split())[:300]
    if not text:
        return
    p = _path(cfg)
    with _lock:
        try:
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"t": round(time.time(), 1), "kind": kind, "text": text},
                                   ensure_ascii=False) + "\n")
            if p.stat().st_size > 120_000:
                lines = p.read_text(encoding="utf-8").splitlines()[-MAX_LINES:]
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass


def recent(cfg, n: int = 40) -> list[dict]:
    p = _path(cfg)
    try:
        lines = p.read_text(encoding="utf-8").splitlines()[-n:]
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out
