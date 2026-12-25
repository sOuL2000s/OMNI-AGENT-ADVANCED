# agent/doctor.py
"""`omni doctor`: check that this install is complete and say what is missing.

Exits 1 when something every install must have is missing or broken, so the
release build uses it to test each finished binary for real.
"""
import io
import json
import tempfile
from pathlib import Path


def _web():
    from .web import server
    missing = [n for n in ["index.html"] + sorted({n for _, n in server._STATIC.values() if n})
               if not (server.INDEX.parent / n).is_file()]
    if missing:
        raise RuntimeError("missing files: " + ", ".join(missing))
    return "all page files present"


def _images():
    from PIL import Image
    from . import media
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.bmp"
        Image.new("RGB", (2400, 60), "red").save(p)
        mime, data = media.load_image(p)
        assert mime == "image/png" and Image.open(io.BytesIO(data)).size[0] == media.MAX_SIDE
    return "resizing and conversion work"


def _tiny_pdf() -> bytes:
    """A one-page PDF that says "omni"."""
    text = b"BT /F 24 Tf 20 40 Td (omni) Tj ET"
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 100]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(text), text), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (i, o)
    xref = b"".join(b"%010d 00000 n \n" % x for x in at)
    return out + (b"xref\n0 6\n0000000000 65535 f \n" + xref + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out))


def _pdf():
    from . import media
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.pdf"
        p.write_bytes(_tiny_pdf())
        if "omni" not in media.pdf_text(p)[0]:
            raise RuntimeError("text extraction returned nothing")
        if not media.pdf_page_images(p, Path(d) / "out"):
            raise RuntimeError("pages cannot be shown as pictures (pypdfium2 missing)")
    return "text and page pictures work"


def _office():
    import docx
    import openpyxl
    import pptx
    docx.Document(), openpyxl.Workbook(), pptx.Presentation()
    return "Word, Excel and PowerPoint work"


def _browser():
    from .cdp import find_browser
    p = find_browser()
    if not p:
        raise RuntimeError("no Chrome, Edge, Brave or Chromium found; the browser tool needs one")
    return p


def _desktop():
    from .tools import computer
    w, h = computer._gui().size()
    return f"screen {w}x{h}"


# (label, check, required everywhere)
CHECKS = (("Web page", _web, True), ("Images", _images, True), ("PDF", _pdf, True), ("Office files", _office, True),
          ("Browser", _browser, False), ("Desktop control", _desktop, False))


def run(as_json=False) -> int:
    rows, bad = [], False
    for label, fn, required in CHECKS:
        try:
            ok, note = True, fn()
        except (Exception, SystemExit) as e:
            ok, note = False, str(e) or type(e).__name__
        bad |= required and not ok
        rows.append({"check": label, "ok": ok, "required": required, "note": note})
    if as_json:
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            print(f"{'ok  ' if r['ok'] else 'FAIL' if r['required'] else 'n/a '}  {r['check']:<16} {r['note']}")
    return 1 if bad else 0
