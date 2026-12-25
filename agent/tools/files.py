# agent/tools/files.py
import fnmatch
import os
import re
import time
from pathlib import Path
from .registry import tool
from ..safety import resolve, confirm

S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}

# Directories we never want to walk into. Both `list_dir` and
# `search_files` use this; `_prune` is called with a Path and returns True
# if the directory should be skipped entirely.
_NOISE_DIRS = {
    ".git", ".hg", ".svn",
    "node_modules", "__pycache__", ".venv", "venv", "env", ".env",
    ".next", ".nuxt", "dist", "build", "target", ".cache",
    "Pods", "DerivedData",
    "AppData", "Library",
    ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".idea", ".vscode",
}


def _prune(path) -> bool:
    """True if this path should be skipped by the directory walkers."""
    name = path.name
    if name in _NOISE_DIRS:
        return True
    # Hidden dot-dirs (but allow the workspace root itself, which is
    # passed as the argument, not discovered during the walk).
    if name.startswith(".") and name not in (".gitkeep",):
        return True
    return False


def _read_text(p: Path):
    """Return (text with \\n newlines, original newline, encoding)."""
    raw = p.read_bytes()
    enc = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        enc = "utf-16"
    text = raw.decode(enc, "replace")
    nl = "\r\n" if text.count("\r\n") > text.count("\n") / 2 and "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), nl, enc


def _write_text(p: Path, text: str, nl="\n", enc="utf-8"):
    """Write exactly these newlines on every OS (no silent CRLF conversion)."""
    text = text.replace("\r\n", "\n")
    if nl != "\n":
        text = text.replace("\n", nl)
    p.write_bytes(text.encode(enc))


def check_syntax(p: Path, text: str) -> str:
    """Cheap parse check after a write, so mistakes surface in the same turn."""
    ext = p.suffix.lower()
    try:
        if ext == ".py":
            import ast
            ast.parse(text)
        elif ext in (".json", ".webmanifest") and text.strip():
            import json
            json.loads(text)
        elif ext == ".toml":
            import tomllib
            tomllib.loads(text)
        elif ext in (".js", ".mjs", ".cjs"):
            import shutil
            import subprocess
            node = shutil.which("node")
            if node:
                r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=15)
                if r.returncode and "Cannot use import statement" not in r.stderr:
                    return "\nSYNTAX PROBLEM in the file you just wrote. Fix it now:\n" + r.stderr.strip()[:700]
        else:
            return ""
    except ImportError:
        return ""
    except SyntaxError as e:
        line = (e.text or "").rstrip()
        return f"\nSYNTAX PROBLEM in the file you just wrote. Fix it now: line {e.lineno}: {e.msg}\n    {line}"
    except ValueError as e:
        return f"\nSYNTAX PROBLEM in the file you just wrote. Fix it now: {e}"
    except Exception:
        return ""
    return "\n(syntax ok)" if ext != ".js" or text else ""


@tool("read_file", "Read a file. Text comes back with line numbers (use start/end, 1-based inclusive, for big files). "
      "Images are shown to you as pictures; PDF, Word, Excel and PowerPoint files come back as text (start/end are pages for a PDF).",
      {"path": S, "start": I, "end": I}, ["path"])
def read_file(cfg, path, start=1, end=None):
    p = resolve(cfg, path)
    if p.is_dir():
        return list_dir(cfg, path)
    if not p.exists():
        raise FileNotFoundError(f"no such file: {p}{_suggest(p)}")
    from .. import media
    kind = media.kind_of(p)
    if kind == "image":
        from .vision import view_image
        return view_image(cfg, path)
    if kind == "pdf":
        from .vision import read_pdf
        return read_pdf(cfg, path, start or 1, end)
    if kind == "document":
        body = media.office_text(p)
        return f"{p}\n{body}"
    if kind in ("file", "audio"):
        return f"{p} is a binary file ({p.stat().st_size} bytes); it has no text to show."
    lines = _read_text(p)[0].splitlines()
    total = len(lines)
    start = max(1, int(start or 1))
    end = min(int(end or total), total)
    if total and start > total:
        return f"{p} has only {total} lines."
    body, size, last = [], 0, end
    for i, l in enumerate(lines[start - 1:end], start):
        l = l if len(l) <= 2000 else l[:2000] + " …[long line cut]"
        size += len(l) + 8
        if size > 19000:
            last = i - 1
            break
        body.append(f"{i}\t{l}")
    more = f"\n...[showing lines {start}-{last} of {total}; call read_file with start={last + 1} for more]" if last < end else ""
    return f"{p} ({total} lines)\n" + "\n".join(body) + more


def _suggest(p: Path) -> str:
    """'Did you mean' for a wrong path."""
    import difflib
    try:
        names = [c.name for c in p.parent.iterdir()] if p.parent.is_dir() else []
    except OSError:
        names = []
    near = difflib.get_close_matches(p.name, names, n=3, cutoff=0.5)
    if near:
        return ". Similar files there: " + ", ".join(near)
    return "" if p.parent.is_dir() else f" (the folder {p.parent} does not exist either)"


@tool("write_file", "Create or overwrite a text file with the full content. Prefer edit_file for changing an existing file.",
      {"path": S, "content": S}, ["path", "content"])
def write_file(cfg, path, content):
    p = resolve(cfg, path, write=True)
    if p.is_dir():
        raise ValueError(f"{p} is a folder; give a file path")
    nl, enc = "\n", "utf-8"
    if p.exists():
        if not _in_ws(cfg, p):
            confirm(cfg, f"Overwrite {p}", tool="write_file")
        try:
            _, nl, enc = _read_text(p)
        except OSError:
            pass
    p.parent.mkdir(parents=True, exist_ok=True)
    _write_text(p, content, nl, enc)
    return f"Wrote {len(content)} chars to {p}" + check_syntax(p, content)


def _in_ws(cfg, p):
    return cfg.workspace == p or cfg.workspace in p.parents


_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u00a0": " ", "\u2013": "-", "\u2014": "-"})


def _locate(text: str, old: str):
    """Find `old`, tolerating whitespace drift. Returns [(start, end, indent_fix)]."""
    spans, i = [], text.find(old)
    while old and i >= 0:
        spans.append((i, i + len(old), None))
        i = text.find(old, i + len(old))
    if spans or not old.strip():
        return spans
    # Models often drop indentation, trailing blanks or curly quotes. Compare line
    # by line on stripped text and accept only a match that is unique.
    want = [l.strip().translate(_QUOTES) for l in old.strip("\n").split("\n")]
    lines = text.split("\n")
    have = [l.strip().translate(_QUOTES) for l in lines]
    offs, pos = [], 0
    for l in lines:
        offs.append(pos)
        pos += len(l) + 1
    old_first = next((l for l in old.strip("\n").split("\n") if l.strip()), "")
    for k in range(len(lines) - len(want) + 1):
        if have[k:k + len(want)] == want and any(want):
            first = next((l for l in lines[k:k + len(want)] if l.strip()), "")
            real = first[:len(first) - len(first.lstrip())]
            given = old_first[:len(old_first) - len(old_first.lstrip())]
            spans.append((offs[k], offs[k + len(want) - 1] + len(lines[k + len(want) - 1]), (given, real)))
    return spans


def _reindent(new: str, fix):
    if not fix or fix[0] == fix[1]:
        return new.strip("\n") if fix else new
    given, real = fix
    out = []
    for l in new.strip("\n").split("\n"):
        out.append(real + l[len(given):] if l.strip() and l.startswith(given) else l)
    return "\n".join(out)


def _apply_edit(text, old, new, replace_all=False):
    if old == new:
        raise ValueError("`old` and `new` are identical; nothing to change.")
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    spans = _locate(text, old)
    if not spans:
        import difflib
        first = next((l.strip() for l in old.split("\n") if l.strip()), "")
        lines = text.split("\n")
        near = difflib.get_close_matches(first, [l.strip() for l in lines], n=1, cutoff=0.5) if first else []
        hint = ""
        if near:
            k = next(i for i, l in enumerate(lines) if l.strip() == near[0])
            hint = " The closest place in the file is:\n" + "\n".join(
                f"{i + 1}\t{lines[i]}" for i in range(max(0, k - 2), min(len(lines), k + len(old.split(chr(10))) + 2)))
        raise ValueError("`old` text not found." + (hint or " Read the file again and copy the text exactly."))
    if len(spans) > 1 and not replace_all:
        raise ValueError(f"`old` matches {len(spans)} places; add surrounding lines so it is unique, or set replace_all=true.")
    for a, b, fix in reversed(spans):
        text = text[:a] + _reindent(new, fix) + text[b:]
    return text, len(spans)


@tool("edit_file",
      "Precise edit: replace exact text `old` with `new` in a file. `old` must match exactly once unless replace_all=true. "
      "Always read the file first and include enough context in `old` to be unique.",
      {"path": S, "old": S, "new": S, "replace_all": B}, ["path", "old", "new"])
def edit_file(cfg, path, old, new, replace_all=False):
    return multi_edit(cfg, path, [{"old": old, "new": new, "replace_all": replace_all}])


@tool("multi_edit",
      "Make several edits to ONE file in one call. They apply in order and all succeed or none is written. "
      "Each edit is {old, new, replace_all?} with the same rules as edit_file.",
      {"path": S, "edits": {"type": "array", "items": {"type": "object", "properties": {
          "old": S, "new": S, "replace_all": B}, "required": ["old", "new"]}}}, ["path", "edits"])
def multi_edit(cfg, path, edits):
    # Work out the result before resolve(write=True) takes its checkpoint.
    p = resolve(cfg, path, write=True)
    if not p.exists():
        raise FileNotFoundError(f"no such file: {p}{_suggest(p)}")
    text, nl, enc = _read_text(p)
    total = 0
    for i, e in enumerate(edits or [], 1):
        try:
            text, n = _apply_edit(text, str(e.get("old") or ""), str(e.get("new") or ""), bool(e.get("replace_all")))
        except ValueError as err:
            raise ValueError((f"edit {i}: " if len(edits) > 1 else "") + str(err))
        total += n
    _write_text(p, text, nl, enc)
    return f"Edited {p}: {total} replacement(s)" + check_syntax(p, text)


@tool("glob_files", "Find files by name pattern, newest first. Examples: '**/*.py', 'src/**/*.test.ts', '*.pdf'.",
      {"pattern": S, "path": S}, ["pattern"])
def glob_files(cfg, pattern, path="."):
    root = resolve(cfg, path)
    pat = pattern.replace("\\", "/").lstrip("/")
    any_depth = "/" not in pat
    rx = re.compile("(?s:" + "".join(
        "(?:.*/)?" if t == "**/" else ".*" if t == "**" else "[^/]*" if t == "*" else "[^/]" if t == "?" else re.escape(t)
        for t in re.findall(r"\*\*/|\*\*|\*|\?|[^*?]+", pat)) + r")\Z", re.I)
    hits, start = [], time.time()
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not _prune(Path(d) / x)]
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
            if rx.match(f if any_depth else rel):
                try:
                    hits.append((os.path.getmtime(os.path.join(d, f)), rel))
                except OSError:
                    pass
        if time.time() - start > 20:
            break
    hits.sort(reverse=True)
    if not hits:
        return f"No files match {pattern} under {root}."
    return "\n".join(h for _, h in hits[:300]) + (f"\n...[{len(hits) - 300} more]" if len(hits) > 300 else "")


@tool("list_dir", "List files in a directory (recursive up to depth). Truncates at ~12000 chars.",
      {"path": S, "depth": I}, [])
def list_dir(cfg, path=".", depth=2):
    root = resolve(cfg, path)
    out = []

    def walk(d, lvl):
        if lvl > depth:
            return
        try:
            children = sorted(d.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))
        except (PermissionError, OSError):
            return
        for c in children:
            if _prune(c):
                continue
            out.append("  " * lvl + c.name + ("/" if c.is_dir() else ""))
            if c.is_dir():
                walk(c, lvl + 1)

    walk(root, 0)
    if not out:
        return "(empty)"
    # The model reads this as text, not lines. A char cap is the honest
    # limit — 12000 chars is roughly 3k tokens, which is safe to inline.
    body = "\n".join(out)
    if len(body) > 12000:
        head = body[:12000]
        return head + f"\n...[truncated at 12000 chars; {len(out)} total entries]"
    return body


@tool("search_files",
      "Regex search (grep) across files. Optional glob filter like '*.py'. "
      "Stops after 30 seconds or 200 hits, whichever comes first.",
      {"pattern": S, "path": S, "glob": S, "timeout": I}, ["pattern"])
def search_files(cfg, pattern, path=".", glob="*", timeout=30):
    root = resolve(cfg, path)
    try:
        rx = re.compile(pattern)
    except re.error:
        rx = re.compile(re.escape(pattern))      # not a valid regex: search literally
    if root.is_file():
        glob, root = root.name, root.parent
    hits = []
    start = time.time()
    hit_limit = 200
    char_limit = 12000

    def _timed_out():
        return (time.time() - start) > timeout

    def _files():
        # Prune noise directories *before* descending, using os.walk
        # instead of rglob so we don't enter directories we'll skip
        # anyway. `rglob` has no way to prune mid-walk.
        for dirpath, dirnames, filenames in os.walk(root):
            # In-place filter so os.walk doesn't descend into them.
            dirnames[:] = [d for d in dirnames
                           if not _prune((root / d)) and d not in _NOISE_DIRS]
            for name in filenames:
                if _prune(Path(os.path.join(dirpath, name))):
                    continue
                if not fnmatch.fnmatch(name, glob):
                    continue
                yield root / os.path.relpath(os.path.join(dirpath, name), root)

    for f in _files():
        if _timed_out():
            hits.append(f"...[search timed out after {timeout}s; {len(hits)} hits so far]")
            break
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, PermissionError, OSError):
            continue
        for i, l in enumerate(text.splitlines(), 1):
            if rx.search(l):
                rel = f.relative_to(root) if f.is_relative_to(root) else f
                hits.append(f"{rel}:{i}: {l.strip()[:200]}")
                if len(hits) >= hit_limit:
                    hits.append(f"...[{hit_limit} hit limit reached]")
                    return _format_hits(hits, char_limit)
                if sum(len(h) + 1 for h in hits) > char_limit:
                    hits.append(f"...[truncated at {char_limit} chars]")
                    return _format_hits(hits, char_limit)
    return _format_hits(hits, char_limit) if hits else "No matches."


def _format_hits(hits, char_limit):
    if not hits:
        return "No matches."
    body = "\n".join(hits)
    if len(body) > char_limit:
        return body[:char_limit] + f"\n...[truncated at {char_limit} chars]"
    return body