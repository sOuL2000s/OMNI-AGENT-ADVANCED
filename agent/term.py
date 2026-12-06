# agent/term.py
"""Terminal presentation: colour theme, width-aware panels and a markdown renderer.

No third-party dependencies. Colour is automatic: truecolor when the terminal
advertises it, 256-colour otherwise, plain text when NO_COLOR is set or the
output is not a terminal.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap
import unicodedata

ANSI_RX = re.compile(r"\033\[[0-9;]*m")


def _color_mode() -> str:
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return "none"
    if os.environ.get("FORCE_COLOR"):
        return "true" if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") else "256"
    if not sys.stdout.isatty():
        return "none"
    if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") or os.environ.get("WT_SESSION"):
        return "true"
    return "256"


MODE = _color_mode()

# name -> (truecolor rgb, 256-colour index). Matches the web UI palette.
_PALETTE = {
    "accent": ((60, 214, 191), 80),
    "accent_dim": ((11, 127, 115), 30),
    "ok": ((60, 214, 191), 80),
    "warn": ((240, 177, 61), 214),
    "bad": ((242, 131, 124), 210),
    "info": ((120, 170, 255), 111),
    "muted": ((138, 154, 168), 245),
    "faint": ((93, 110, 125), 240),
    "code": ((226, 200, 140), 180),
    "ink": ((232, 238, 243), 255),
}


def fg(name: str) -> str:
    if MODE == "none":
        return ""
    rgb, idx = _PALETTE[name]
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m" if MODE == "true" else f"\033[38;5;{idx}m"


RESET = "" if MODE == "none" else "\033[0m"
BOLD = "" if MODE == "none" else "\033[1m"
DIM = "" if MODE == "none" else "\033[2m"
ITALIC = "" if MODE == "none" else "\033[3m"
UNDERLINE = "" if MODE == "none" else "\033[4m"


def paint(text, name="", *, bold=False, dim=False, italic=False, underline=False) -> str:
    if MODE == "none" or not (name or bold or dim or italic or underline):
        return str(text)
    pre = (BOLD if bold else "") + (DIM if dim else "") + (ITALIC if italic else "") + \
          (UNDERLINE if underline else "") + (fg(name) if name else "")
    return f"{pre}{text}{RESET}"


def visible_len(s: str) -> int:
    s = ANSI_RX.sub("", s)
    n = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        n += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return n


def pad(s: str, width: int) -> str:
    return s + " " * max(0, width - visible_len(s))


def term_width(default=100, cap=110, floor=40) -> int:
    try:
        w = shutil.get_terminal_size((default, 24)).columns
    except Exception:
        w = default
    return max(floor, min(cap, w))


# ----------------------------------------------------------------- panels
def panel(title: str, body: str, color="accent", width: int | None = None) -> str:
    """A rounded box that adapts to the terminal width."""
    width = width or term_width()
    inner = width - 4
    c = lambda t: paint(t, color)
    head = f" {title} " if title else ""
    out = [c("╭") + paint(head, color, bold=True) + c("─" * max(1, width - 2 - visible_len(head))) + c("╮")]
    for para in (body or "").rstrip().split("\n") or [""]:
        lines = textwrap.wrap(para, width=inner, replace_whitespace=False, drop_whitespace=False,
                              break_long_words=True) or [""]
        for ln in lines:
            out.append(c("│") + " " + pad(ln, inner) + " " + c("│"))
    out.append(c("╰" + "─" * (width - 2) + "╯"))
    return "\n".join(out)


def rule(label: str = "", width: int | None = None, color="faint") -> str:
    width = width or term_width()
    if not label:
        return paint("─" * width, color)
    lab = f" {label} "
    side = 3
    return paint("─" * side, color) + paint(lab, "muted") + paint("─" * max(0, width - side - len(lab)), color)


def kv(rows, key_w: int | None = None) -> str:
    key_w = key_w or max((visible_len(k) for k, _ in rows), default=0)
    return "\n".join(f"{paint(pad(k, key_w), 'muted')}  {v}" for k, v in rows)


# ----------------------------------------------------------------- markdown
_INLINE_RX = re.compile(r"(`[^`\n]+`|\*\*[^*\n]+\*\*|~~[^~\n]+~~|(?<![\w*])\*[^*\s][^*\n]*\*(?![\w*])|\[[^\]\n]+\]\(https?://[^)\s]+\))")


def _inline(text: str) -> str:
    if MODE == "none":
        text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text)
        return re.sub(r"\*\*([^*]+)\*\*", r"\1", text)

    def sub(m):
        t = m.group(0)
        if t[0] == "`":
            return paint(" " + t[1:-1] + " ", "code")
        if t.startswith("**"):
            return paint(t[2:-2], bold=True)
        if t.startswith("~~"):
            return DIM + t[2:-2] + RESET
        if t[0] == "*":
            return paint(t[1:-1], italic=True)
        mm = re.match(r"\[([^\]]+)\]\(([^)]+)\)", t)
        return paint(mm.group(1), "info", underline=True) + paint(f" ({mm.group(2)})", "faint")
    return _INLINE_RX.sub(sub, text)


def _wrap(text: str, width: int, first: str = "", rest: str = "") -> list[str]:
    lines = textwrap.wrap(text, width=max(10, width - visible_len(first)), break_long_words=True,
                          break_on_hyphens=False) or [""]
    return [(first if i == 0 else rest) + _inline(ln) for i, ln in enumerate(lines)]


def _table(rows: list[list[str]], aligns: list[str], width: int, indent: str) -> list[str]:
    ncol = len(rows[0])
    cells = [[_inline(c) for c in r] + [""] * (ncol - len(r)) for r in rows]
    colw = [max(visible_len(r[i]) for r in cells) for i in range(ncol)]
    budget = width - len(indent) - (3 * ncol + 1)
    while sum(colw) > budget and max(colw) > 12:          # shrink the widest column
        colw[colw.index(max(colw))] -= 1
    def fmt(r, bold=False):
        parts = []
        for i, c in enumerate(r):
            txt = c if visible_len(c) <= colw[i] else ANSI_RX.sub("", c)[:max(1, colw[i] - 1)] + "…"
            if bold:
                txt = paint(ANSI_RX.sub("", txt), bold=True)
            gap = max(0, colw[i] - visible_len(txt))
            if aligns[i] == "right":
                parts.append(" " * gap + txt)
            elif aligns[i] == "center":
                parts.append(" " * (gap // 2) + txt + " " * (gap - gap // 2))
            else:
                parts.append(txt + " " * gap)
        return paint("│", "faint") + paint("│", "faint").join(" " + p + " " for p in parts) + paint("│", "faint")
    line = lambda l, m, r: paint(l + m.join("─" * (w + 2) for w in colw) + r, "faint")
    out = [indent + line("┌", "┬", "┐"), indent + fmt(cells[0], bold=True), indent + line("├", "┼", "┤")]
    out += [indent + fmt(r) for r in cells[1:]]
    out.append(indent + line("└", "┴", "┘"))
    return out


def render_markdown(text: str, width: int | None = None, indent: str = "  ") -> str:
    width = (width or term_width()) - len(indent)
    out: list[str] = []
    lines = (text or "").replace("\r\n", "\n").split("\n")
    i, n = 0, len(lines)
    while i < n:
        ln = lines[i]
        m = re.match(r"^\s*```\s*([\w+#.-]*)\s*$", ln)
        if m:                                                    # fenced code
            lang, body = m.group(1), []
            i += 1
            while i < n and not re.match(r"^\s*```\s*$", lines[i]):
                body.append(lines[i]); i += 1
            i += 1
            head = f" {lang} " if lang else ""
            out.append(paint("╭" + head + "─" * max(1, min(width, 60) - visible_len(head) - 1), "faint"))
            for b in body:
                out.append(paint("│ ", "faint") + paint(b, "code") if MODE != "none" else "| " + b)
            out.append(paint("╰" + "─" * max(1, min(width, 60) - 1), "faint"))
            continue
        if re.match(r"^\s*\|.*\|\s*$", ln) and i + 1 < n and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            hdr = [c.strip() for c in ln.strip().strip("|").split("|")]
            al = []
            for c in [c.strip() for c in lines[i + 1].strip().strip("|").split("|")]:
                al.append("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "left")
            rows = [hdr]
            i += 2
            while i < n and re.match(r"^\s*\|.*\|\s*$", lines[i]):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")]); i += 1
            al += ["left"] * (len(hdr) - len(al))
            out += _table(rows, al, width + len(indent), "")
            continue
        if not ln.strip():
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", ln)
        if m:
            if out and out[-1] != "":
                out.append("")
            lvl, txt = len(m.group(1)), m.group(2)
            out.append(paint(txt, "accent", bold=True, underline=(lvl == 1)))
            i += 1
            continue
        if re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", ln):
            out.append(paint("─" * min(width, 60), "faint")); i += 1; continue
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)", ln)
        if m:
            depth = len(m.group(1)) // 2
            bullet = paint("•", "accent") if not m.group(2)[0].isdigit() else paint(m.group(2), "accent")
            task = re.match(r"^\[( |x|X)\]\s+(.*)", m.group(3))
            body = m.group(3)
            if task:
                bullet = paint("☑" if task.group(1) != " " else "☐", "accent")
                body = task.group(2)
            pre = "  " * depth + bullet + " "
            out += _wrap(body, width, pre, "  " * depth + " " * (visible_len(bullet) + 1))
            i += 1
            continue
        m = re.match(r"^\s*>\s?(.*)", ln)
        if m:
            out += _wrap(m.group(1), width, paint("▎ ", "accent_dim"), paint("▎ ", "accent_dim"))
            i += 1
            continue
        # paragraph: gather consecutive plain lines
        para = [ln.strip()]
        i += 1
        while i < n and lines[i].strip() and not re.match(r"^\s*(```|#{1,4}\s|[-*+]\s|\d+[.)]\s|>|\|)", lines[i]):
            para.append(lines[i].strip()); i += 1
        out += _wrap(" ".join(para), width)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(indent + l if l else l for l in out)


def visual_rows(text: str, cols: int, indent: int = 2) -> int:
    """How many terminal rows `text` occupies when printed raw with an indent."""
    total = 0
    for ln in text.split("\n"):
        total += max(1, -(-(visible_len(ln) + indent) // max(1, cols)))
    return total



# ---------------------------------------------------------------- logo
_LOGO = [
    " ██████╗ ███╗   ███╗███╗   ██╗██╗",
    "██╔═══██╗████╗ ████║████╗  ██║██║",
    "██║   ██║██╔████╔██║██╔██╗ ██║██║",
    "██║   ██║██║╚██╔╝██║██║╚██╗██║██║",
    "╚██████╔╝██║ ╚═╝ ██║██║ ╚████║██║",
    " ╚═════╝ ╚═╝     ╚═╝╚═╝  ╚═══╝╚═╝",
]
_LOGO_ASCII = [
    "  ___  __  __ _  _ ___ ",
    " / _ \\|  \\/  | \\| |_ _|",
    "| (_) | |\\/| | .` || | ",
    " \\___/|_|  |_|_|\\_|___|",
]
_GRAD = ((60, 214, 191), (120, 170, 255))      # teal -> periwinkle, same as the web accent


def unicode_ok() -> bool:
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        "█╗─│•◆●❯".encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient(text: str, a=_GRAD[0], b=_GRAD[1], bold=False) -> str:
    """Colour text left-to-right. Degrades to a single accent colour on 256-colour terminals."""
    if MODE == "none":
        return text
    if MODE != "true":
        return paint(text, "accent", bold=bold)
    n = max(len(text) - 1, 1)
    out = []
    for i, ch in enumerate(text):
        if ch == " ":
            out.append(ch)
            continue
        r, g, bl = _lerp(a, b, i / n)
        out.append(f"\033[38;2;{r};{g};{bl}m{ch}")
    return (BOLD if bold else "") + "".join(out) + RESET


def logo_lines() -> list[str]:
    """The OMNI wordmark as a list of coloured lines (all the same visible width)."""
    rows = _LOGO if unicode_ok() else _LOGO_ASCII
    w = max(len(r) for r in rows)
    return [gradient(r.ljust(w), bold=True) for r in rows]


def logo_width() -> int:
    return max(len(r) for r in (_LOGO if unicode_ok() else _LOGO_ASCII))


def setup_stdio() -> None:
    """Make output safe everywhere: UTF-8 on Windows consoles, ANSI enabled, never crash on a glyph."""
    if sys.platform == "win32":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            k.SetConsoleOutputCP(65001)
            for h in (-11, -12):                       # stdout, stderr: enable ANSI escape processing
                handle = k.GetStdHandle(h)
                mode = ctypes.c_uint32()
                if k.GetConsoleMode(handle, ctypes.byref(mode)):
                    k.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            if sys.platform == "win32":
                stream.reconfigure(encoding="utf-8", errors="replace")
            else:
                stream.reconfigure(errors="replace")
        except Exception:
            pass
