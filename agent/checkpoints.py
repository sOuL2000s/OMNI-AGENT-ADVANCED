# agent/checkpoints.py
"""File checkpoints: every file Omni's own tools change can be put back.

The first time a tool is about to write a file in a turn, its current bytes
are stored under data/checkpoints/<session>/<turn>/. The UI shows a diff per
file and can revert one file or the whole turn.

Scope, stated plainly: this covers Omni's file and Office tools. Files changed
by shell commands or by Python code the model runs are not tracked.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import shutil
import threading
import time
from pathlib import Path

MAX_FILE = 20 * 1024 * 1024
KEEP_TURNS = 40
_lock = threading.RLock()


def _dir(cfg, sid) -> Path:
    safe = "".join(c for c in str(sid) if c.isalnum() or c in "-_")[:64] or "cli"
    return Path(cfg.data_dir) / "checkpoints" / safe


def _load(d: Path) -> dict:
    try:
        return json.loads((d / "index.json").read_text(encoding="utf-8"))
    except Exception:
        return {"files": {}}


def _save(d: Path, idx: dict):
    (d / "index.json").write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")


def _hash(p: Path):
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def snapshot(cfg, path):
    """Called right before a write. Cheap, and never blocks the write itself."""
    try:
        from .tools.registry import get_run
        run = get_run()
        sid, turn = run.get("session_id"), run.get("turn_id")
        if not sid or not turn:
            return
        sid = str(sid).split("-sub")[0]
        p = Path(path)
        with _lock:
            d = _dir(cfg, sid) / str(turn)
            idx = _load(d)
            key = str(p)
            if key in idx["files"]:
                return
            d.mkdir(parents=True, exist_ok=True)
            rec = {"existed": p.is_file(), "t": time.time()}
            if rec["existed"]:
                if p.stat().st_size > MAX_FILE:
                    rec["skipped"] = "too large"
                else:
                    rec["blob"] = hashlib.sha1(key.encode()).hexdigest()[:16]
                    shutil.copyfile(p, d / rec["blob"])
            idx["files"][key] = rec
            _save(d, idx)
            root = _dir(cfg, sid)
            for old in sorted((x for x in root.iterdir() if x.is_dir()), key=lambda x: x.name)[:-KEEP_TURNS]:
                shutil.rmtree(old, ignore_errors=True)
    except Exception:
        pass


def _text(b):
    if b is None:
        return ""
    if b"\x00" in b[:4096]:
        return None
    return b.decode("utf-8", "replace")


def _diff(before, after, name):
    a, b = _text(before), _text(after)
    if a is None or b is None:
        return None, 0, 0
    lines = list(difflib.unified_diff(a.splitlines(), b.splitlines(), name, name, lineterm="", n=3))[2:]
    return ("\n".join(lines), sum(l.startswith("+") for l in lines), sum(l.startswith("-") for l in lines))


def changes(cfg, sid, turn, with_diff=True) -> list:
    d = _dir(cfg, sid) / str(turn)
    out = []
    for key, rec in _load(d)["files"].items():
        p = Path(key)
        before = (d / rec["blob"]).read_bytes() if rec.get("blob") and (d / rec["blob"]).exists() else None
        after = p.read_bytes() if p.is_file() else None
        if before == after and not rec.get("skipped"):
            continue
        diff, plus, minus = _diff(before, after, p.name)
        row = {"path": key, "name": p.name, "added": plus, "removed": minus,
               "status": "deleted" if after is None else ("created" if not rec["existed"] else "edited"),
               "binary": diff is None, "revertable": not rec.get("skipped")}
        if with_diff:
            row["diff"] = (diff or "")[:60_000]
        out.append(row)
    return out


def seal(cfg, sid, turn):
    """Remember how files looked when the turn ended, to detect later edits."""
    d = _dir(cfg, sid) / str(turn)
    with _lock:
        idx = _load(d)
        if not idx["files"]:
            return
        for key, rec in idx["files"].items():
            rec["after"] = _hash(Path(key))
        _save(d, idx)


def revert(cfg, sid, turn, path=None, force=False) -> dict:
    d = _dir(cfg, sid) / str(turn)
    done, conflicts = [], []
    with _lock:
        idx = _load(d)
        todo = {k: r for k, r in idx["files"].items() if (path is None or k == path) and not r.get("skipped")}
        if not force:
            conflicts = [k for k, r in todo.items()
                         if "after" in r and _hash(Path(k)) != r["after"]]
            if conflicts:
                return {"reverted": [], "conflicts": conflicts}
        for key, rec in todo.items():
            p = Path(key)
            if rec["existed"]:
                p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(d / rec["blob"], p)
            elif p.exists():
                p.unlink()
            idx["files"].pop(key)
            done.append(key)
        if d.exists():
            _save(d, idx)
    return {"reverted": done, "conflicts": []}


def forget(cfg, sid):
    shutil.rmtree(_dir(cfg, sid), ignore_errors=True)
