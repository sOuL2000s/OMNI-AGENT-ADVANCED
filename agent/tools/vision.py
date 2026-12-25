# agent/tools/vision.py
"""Tools that let the model look at pictures and pages."""
from pathlib import Path

from .registry import tool, attach_image
from ..safety import resolve
from .. import media

S = {"type": "string"}
I = {"type": "integer"}


@tool("view_image",
      "Look at an image file (screenshot, photo, chart, scan, design). The picture is shown to you right after this "
      "call. Use it whenever the answer depends on what an image contains, and to check images you made.",
      {"path": S}, ["path"])
def view_image(cfg, path):
    p = resolve(cfg, path)
    if not p.exists():
        from .files import _suggest
        raise FileNotFoundError(f"no such file: {p}{_suggest(p)}")
    mime, data = media.load_image(p)
    if not attach_image(p, p.name):
        return f"{p} is an image ({mime}); it cannot be shown in this context."
    size = ""
    try:
        from PIL import Image
        with Image.open(p) as im:
            size = f", {im.size[0]}x{im.size[1]} px"
    except Exception:
        pass
    return f"{p} ({mime}{size}). The image follows."


@tool("read_pdf",
      "Read a PDF as text, page by page. Set as_images=true to SEE the pages instead (scans, tables, figures, layout); "
      "scanned pages are shown as images automatically.",
      {"path": S, "first_page": I, "last_page": I, "as_images": {"type": "boolean"}}, ["path"])
def read_pdf(cfg, path, first_page=1, last_page=None, as_images=False):
    p = resolve(cfg, path)
    if not p.exists():
        raise FileNotFoundError(f"no such file: {p}")
    text, n = media.pdf_text(p, first_page or 1, last_page)
    real = "".join(l for l in text.splitlines() if not l.startswith("--- page")).strip()
    note = ""
    if as_images or len(real) < 40:
        files = media.pdf_page_images(p, Path(cfg.data_dir) / "uploads" / "_pages", first_page or 1, last_page)
        for f in files:
            attach_image(f, f.name)
        if files:
            note = f"\n{len(files)} page image(s) follow."
        elif len(real) < 40:
            note = "\nThis looks like a scan and pypdfium2 is not installed, so its pages cannot be shown."
    return f"{p} ({n} pages)\n{text}{note}"
