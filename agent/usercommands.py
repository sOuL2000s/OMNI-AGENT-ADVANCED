# agent/usercommands.py
"""Your own slash commands: one Markdown file each.

Looked up in the workspace (.omni/commands, .claude/commands), then in
data/commands. `/review src/app.py` sends the text of review.md with
$ARGUMENTS (or $1, $2 ...) filled in. `/skill-name details` works for any
saved skill too.
"""
import re
from pathlib import Path


def _dirs(cfg):
    return [Path(cfg.workspace) / ".omni" / "commands", Path(cfg.workspace) / ".claude" / "commands",
            Path(cfg.data_dir) / "commands"]


def listing(cfg):
    """[(name, one-line description, path)], first match wins."""
    out, seen = [], set()
    for d in _dirs(cfg):
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.md"))[:200]:
            name = p.relative_to(d).with_suffix("").as_posix().replace("/", ":")
            if name in seen:
                continue
            seen.add(name)
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = re.search(r"(?m)^description:\s*(.+)$", text[:1500])
            desc = m.group(1).strip("\"' ") if m else next((l.strip("# ").strip() for l in text.splitlines() if l.strip()), "")
            out.append((name, desc[:140], p))
    return out


def expand(cfg, text):
    """Return the full prompt for `/name args`, or `text` unchanged."""
    m = re.match(r"/([\w:.\-]+)(?:\s+(.*))?\Z", (text or "").strip(), re.S)
    if not m:
        return text
    name, args = m.group(1), (m.group(2) or "").strip()
    for n, _, p in listing(cfg):
        if n == name:
            body = p.read_text(encoding="utf-8", errors="replace")
            body = re.sub(r"\A---\n.*?\n---\n", "", body, flags=re.S)
            had = "$ARGUMENTS" in body or re.search(r"\$\d", body)
            words = args.split()
            body = body.replace("$ARGUMENTS", args)
            body = re.sub(r"\$(\d)", lambda k: words[int(k.group(1)) - 1] if 0 < int(k.group(1)) <= len(words) else "", body)
            return body.strip() + ("" if had or not args else "\n\n" + args)
    try:
        from .tools import skills
        if skills._path_for(cfg, name).exists():
            return f"Use the saved skill `{name}`: read it with skill_read first, then follow it." + (f"\n\nDetails: {args}" if args else "")
    except ValueError:
        pass
    return text
