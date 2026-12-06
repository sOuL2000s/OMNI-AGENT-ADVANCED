# agent/tools/skills.py
"""Skills: reusable procedures the agent writes, reads and *improves*.

A skill is a Markdown file under ``data/skills/<name>.md`` with a small
front-matter block::

    ---
    name: deploy-netlify
    description: Build the site and deploy it to Netlify from the CLI
    source: auto            # auto = written by the agent, user = written by hand
    created: 2026-12-06T10:15:00
    updated: 2026-12-06T10:15:00
    uses: 3
    version: 2
    ---
    # Deploy to Netlify
    1. ...

How it fits the learning loop (the Hermes idea, made local and auditable):

* the system prompt carries a compact **index** (name — description) of the
  best skills, so the model knows what exists without loading every body
  (progressive disclosure);
* ``skill_read`` loads one body on demand and counts the use;
* after a hard multi-step task the reflection pass (agent/reflect.py) may
  *create* a skill; when a skill was used and the run revealed a better way
  it may *improve* it;
* every overwrite keeps the previous text in ``data/skills/.history/`` so an
  automatic edit can always be rolled back (``skill_rollback``).

Files without front-matter (written by older versions or by hand) work too.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from .registry import tool
from ..safety import confirm


NAME_RE = re.compile(r"^[a-zA-Z0-9_.\-]{1,64}$")
_LOCK = threading.RLock()
MAX_BODY = 20_000


def _skills_dir(cfg) -> Path:
    d = cfg.data_dir / "skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _history_dir(cfg) -> Path:
    d = _skills_dir(cfg) / ".history"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path_for(cfg, name: str) -> Path:
    name = (name or "").strip()
    if not NAME_RE.match(name) or name.startswith("."):
        raise ValueError("skill name must be 1-64 chars: letters, digits, _ . -")
    return _skills_dir(cfg) / f"{name}.md"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- file format
def parse(text: str):
    """Return (meta:dict, title:str, body:str). Tolerates missing front-matter."""
    meta = {}
    lines = (text or "").lstrip("﻿").splitlines()
    i = 0
    if lines and lines[0].strip() == "---":
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                for ln in lines[1:j]:
                    k, sep, v = ln.partition(":")
                    if sep and k.strip():
                        meta[k.strip().lower()] = v.strip()
                i = j + 1
                break
    rest = lines[i:]
    title, start = "", 0
    for k, ln in enumerate(rest):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("# "):
            title, start = s[2:].strip(), k + 1
        else:
            title, start = s[:80], k
        break
    return meta, title, "\n".join(rest[start:]).strip()


def _title_and_body(text: str):
    """Back-compat helper used by the web server."""
    _, title, body = parse(text)
    return title, body


def _one_line(body: str) -> str:
    for ln in body.splitlines():
        s = ln.strip()
        if s and not s.startswith("#"):
            return s[:140]
    return ""


def _render(name, meta, title, body) -> str:
    keys = ["name", "description", "source", "created", "updated", "uses", "version"]
    head = ["---"]
    for k in keys:
        v = meta.get(k)
        if k == "name":
            v = name
        if v not in (None, ""):
            head.append(f"{k}: {str(v).replace(chr(10), ' ')}")
    for k, v in meta.items():
        if k not in keys and v not in (None, ""):
            head.append(f"{k}: {str(v).replace(chr(10), ' ')}")
    head.append("---")
    return "\n".join(head) + f"\n# {title or name}\n\n{body.strip()}\n"


def _read(cfg, name):
    p = _path_for(cfg, name)
    if not p.exists():
        return None
    text = p.read_text(encoding="utf-8")
    meta, title, body = parse(text)
    return p, meta, title, body


def _list_files(cfg):
    out = []
    for p in sorted(_skills_dir(cfg).glob("*.md")):
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        meta, title, body = parse(text)
        out.append({"name": p.stem, "title": title or p.stem,
                    "summary": meta.get("description") or _one_line(body),
                    "description": meta.get("description") or _one_line(body),
                    "source": meta.get("source") or "user",
                    "uses": int(meta.get("uses") or 0) if str(meta.get("uses") or "0").isdigit() else 0,
                    "version": int(meta.get("version") or 1) if str(meta.get("version") or "1").isdigit() else 1,
                    "updated": meta.get("updated") or "",
                    "size": len(text)})
    return out


def _backup(cfg, p: Path):
    try:
        if p.exists():
            dst = _history_dir(cfg) / f"{p.stem}.{time.strftime('%Y%m%d-%H%M%S')}.md"
            n = 0
            while dst.exists():
                n += 1
                dst = dst.with_name(f"{p.stem}.{time.strftime('%Y%m%d-%H%M%S')}-{n}.md")
            dst.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
            # keep the last 10 versions per skill
            olds = sorted(_history_dir(cfg).glob(f"{p.stem}.*.md"))
            for o in olds[:-10]:
                try:
                    o.unlink()
                except OSError:
                    pass
    except OSError:
        pass


# ---------------------------------------------------------------- public helpers
def save_skill(cfg, name, body, title=None, description=None, source="user",
               allow_overwrite=True):
    """Create or replace a skill (no approval prompt: callers decide).

    Returns (created: bool, version: int). Previous text is archived.
    """
    body = (body or "").strip()
    if not body:
        raise ValueError("skill body is empty")
    if len(body) > MAX_BODY:
        raise ValueError(f"skill body too long ({len(body)} chars, max {MAX_BODY})")
    with _LOCK:
        p = _path_for(cfg, name)
        old = _read(cfg, name)
        if old and not allow_overwrite:
            raise ValueError(f"skill '{name}' already exists")
        meta = dict(old[1]) if old else {}
        version = int(meta.get("version") or 0) + 1 if str(meta.get("version") or "0").isdigit() else 2
        meta.update({
            "name": name,
            "description": (description or meta.get("description") or _one_line(body))[:200],
            "source": meta.get("source") if (old and source == "user" and meta.get("source")) else source,
            "created": meta.get("created") or _now(),
            "updated": _now(),
            "uses": meta.get("uses") or 0,
            "version": version,
        })
        if old:
            _backup(cfg, p)
            title = title or old[2]
        _write_atomic(p, _render(name, meta, (title or name).strip(), body))
        return (old is None), version


def _write_atomic(p: Path, text: str):
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    import os
    os.replace(tmp, p)


def record_use(cfg, name):
    try:
        with _LOCK:
            r = _read(cfg, name)
            if not r:
                return
            p, meta, title, body = r
            meta["uses"] = int(meta.get("uses") or 0) + 1 if str(meta.get("uses") or "0").isdigit() else 1
            meta["last_used"] = _now()
            _write_atomic(p, _render(name, meta, title, body))
    except Exception:
        pass


def index_for_prompt(cfg, max_items=40, max_chars=2600) -> str:
    """Compact 'name — description' lines for the system prompt."""
    try:
        rows = _list_files(cfg)
    except Exception:
        return ""
    if not rows:
        return ""
    rows.sort(key=lambda r: (r["uses"], r["updated"] or ""), reverse=True)
    out, used = [], 0
    for r in rows[:max_items]:
        ln = f"- {r['name']}: {(r['description'] or r['title'])[:120]}"
        if used + len(ln) + 1 > max_chars:
            out.append(f"- (+{len(rows) - len(out)} more — call skill_list)")
            break
        out.append(ln)
        used += len(ln) + 1
    return "\n".join(out)


_STOP = set("a an and are as at be but by can do for from has have how i in is it its me my of on or our so that the "
            "their then this to up us use want was we what when where which with you your please make get need "
            "file files run using new add create write read check help".split())


def _terms(text: str) -> set:
    import re as _re
    return {w for w in _re.findall(r"[a-z][a-z0-9]{2,}", (text or "").lower().replace("_", " ").replace("-", " "))
            if w not in _STOP}


def relevant(cfg, user_text: str, k: int = 3, min_score: float = 0.34):
    """Skills whose name/description overlap the request: [(name, description, score)].

    Cheap keyword overlap (no model call). Used to nudge the model to read a
    matching skill FIRST, which is what makes saved skills actually get used.
    """
    want = _terms(user_text)
    if not want:
        return []
    out = []
    try:
        rows = _list_files(cfg)
    except Exception:
        return []
    for r in rows:
        have = _terms(r["name"]) | _terms(r["description"]) | _terms(r["title"])
        if not have:
            continue
        hit = want & have
        if not hit:
            continue
        score = len(hit) / max(2, min(len(have), 6))
        if len(hit) >= 2 or score >= 0.6:
            if score >= min_score:
                out.append((r["name"], r["description"], round(score, 2)))
    out.sort(key=lambda x: -x[2])
    return out[:k]


# ---------------------------------------------------------------- tools
@tool(
    "skill_list",
    "List every saved skill (name, description, how often used). Use this "
    "BEFORE improvising a multi-step workflow — a saved skill may already "
    "do exactly this.",
    {},
    [],
)
def skill_list(cfg):
    rows = _list_files(cfg)
    if not rows:
        return "No skills saved yet. You can create one with skill_save."
    return "\n".join(
        f"{r['name']} — {r['description'] or r['title']}"
        f"  [{r['source']}, v{r['version']}, used {r['uses']}x]" for r in rows)


@tool(
    "skill_read",
    "Load the full instructions of a saved skill and follow them. If you "
    "discover during the task that a step is wrong, outdated or missing, "
    "fix the skill afterwards with skill_patch so it gets better.",
    {"name": {"type": "string"}},
    ["name"],
)
def skill_read(cfg, name):
    try:
        r = _read(cfg, name)
    except ValueError as e:
        return f"ERROR: {e}"
    if not r:
        return f"ERROR: no skill named '{name}'. Try skill_list."
    p, meta, title, body = r
    record_use(cfg, name)
    return (f"# {title or name}\n(skill '{name}', v{meta.get('version', 1)}, "
            f"{meta.get('source', 'user')})\n\n{body}")


@tool(
    "skill_save",
    "Create or overwrite a skill. The body must be a complete, self-contained "
    "recipe (imperative steps, concrete tool names and commands, how to verify "
    "success, known pitfalls). `description` is ONE line saying when to use it. "
    "The old version is archived, so overwriting is safe.",
    {"name": {"type": "string", "description": "short slug, e.g. deploy-netlify"},
     "description": {"type": "string", "description": "one line: when to use this skill"},
     "title": {"type": "string"},
     "body": {"type": "string"}},
    ["name", "body"],
)
def skill_save(cfg, name, body, title=None, description=None):
    try:
        created, version = save_skill(cfg, name, body, title=title,
                                      description=description, source="agent")
    except ValueError as e:
        return f"ERROR: {e}"
    return f"{'Created' if created else 'Updated'} skill '{name}' (v{version}, {len(body)} chars)"


@tool(
    "skill_patch",
    "Improve an existing skill with a targeted edit: replace the exact text "
    "`old` with `new` inside the skill body. Use after a run showed a step was "
    "wrong or a better way exists. Fails if `old` is not found exactly once.",
    {"name": {"type": "string"},
     "old": {"type": "string", "description": "exact existing text (unique)"},
     "new": {"type": "string", "description": "replacement text"}},
    ["name", "old", "new"],
)
def skill_patch(cfg, name, old, new):
    with _LOCK:
        try:
            r = _read(cfg, name)
        except ValueError as e:
            return f"ERROR: {e}"
        if not r:
            return f"ERROR: no skill named '{name}'"
        p, meta, title, body = r
        n = body.count(old) if old else 0
        if n == 0:
            return "ERROR: `old` text not found in the skill body (re-read it with skill_read)."
        if n > 1:
            return f"ERROR: `old` matches {n} places; include more surrounding text."
        new_body = body.replace(old, new, 1)
        try:
            save_skill(cfg, name, new_body, title=title, source=meta.get("source") or "agent")
        except ValueError as e:
            return f"ERROR: {e}"
    return f"Patched skill '{name}'."


@tool(
    "skill_rollback",
    "Restore the previous version of a skill (undo the last save/patch).",
    {"name": {"type": "string"}},
    ["name"],
)
def skill_rollback(cfg, name):
    try:
        _path_for(cfg, name)
    except ValueError as e:
        return f"ERROR: {e}"
    olds = sorted(_history_dir(cfg).glob(f"{name}.*.md"))
    if not olds:
        return f"ERROR: no earlier version of '{name}' is archived."
    last = olds[-1]
    with _LOCK:
        p = _path_for(cfg, name)
        _write_atomic(p, last.read_text(encoding="utf-8"))
        try:
            last.unlink()
        except OSError:
            pass
    return f"Restored the previous version of '{name}'."


@tool(
    "skill_delete",
    "Delete a saved skill. Asks for approval first.",
    {"name": {"type": "string"}},
    ["name"],
)
def skill_delete(cfg, name):
    try:
        p = _path_for(cfg, name)
    except ValueError as e:
        return f"ERROR: {e}"
    if not p.exists():
        return f"ERROR: no skill named '{name}'"
    confirm(cfg, f"Delete skill '{name}'", tool="skill_delete")
    _backup(cfg, p)
    try:
        p.unlink()
    except OSError as e:
        return f"ERROR: could not delete {p}: {e}"
    return f"Deleted skill '{name}'"


@tool(
    "skill_run",
    "Load a skill and return its instructions so you can execute them "
    "now. Same as skill_read.",
    {"name": {"type": "string"}},
    ["name"],
)
def skill_run(cfg, name):
    return skill_read(cfg, name)
