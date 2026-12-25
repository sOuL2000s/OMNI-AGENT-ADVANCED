# agent/hooks.py
"""User-defined hooks: run your own command around tool calls.

data/hooks.json (only you can edit it; Omni's file tools refuse to):

  {"PreToolUse":  [{"matcher": "run_shell|write_file", "command": "python guard.py"}],
   "PostToolUse": [{"matcher": "edit_file", "command": "npx prettier --write ."}],
   "Stop":        [{"command": "notify-send 'Omni finished'"}]}

The command receives a JSON object on stdin. For PreToolUse, exit code 2
blocks the call and whatever it printed is given to the model as the reason.
Any other failure is logged and ignored.
"""
import json
import re
import subprocess

from . import logs

EVENTS = ("PreToolUse", "PostToolUse", "Stop")


def _load(cfg):
    p = cfg.data_dir / "hooks.json"
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except Exception as e:
        logs.warn(f"hooks.json ignored: {e}")
        return {}


def fire(cfg, event, tool="", payload=None):
    """Return a block reason (PreToolUse only) or None."""
    for h in _load(cfg).get(event) or []:
        if not isinstance(h, dict) or not h.get("command"):
            continue
        try:
            if tool and h.get("matcher") and not re.fullmatch(h["matcher"], tool):
                continue
            r = subprocess.run(h["command"], shell=True, cwd=str(cfg.workspace), text=True,
                               input=json.dumps({"event": event, "tool": tool, **(payload or {})}),
                               capture_output=True, timeout=int(h.get("timeout") or 60))
        except Exception as e:
            logs.warn(f"hook {event} failed: {e}")
            continue
        if r.returncode == 2 and event == "PreToolUse":
            return (r.stdout + r.stderr).strip()[:2000] or "blocked by a hook"
        if r.returncode:
            logs.warn(f"hook {event} exited {r.returncode}: {(r.stderr or r.stdout)[:200]}")
    return None
