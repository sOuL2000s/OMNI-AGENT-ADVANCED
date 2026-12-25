# agent/media.py
"""Attachments: turn files into something a model can actually use.

  images      -> sent to the model as real pixels (see llm._apply_images);
  PDF         -> extracted text, plus rendered pages when it is a scan;
  Office/text -> extracted text, inlined in the message;
  anything else -> the path, so the model can open it with its tools.

Pillow, pypdf and pypdfium2 are used when present. Without them images still
work as long as they are already PNG/JPEG/WebP/GIF of a reasonable size.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import threading
from pathlib import Path

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".ico", ".heic", ".avif"}
NATIVE = {"image/png", "image/jpeg", "image/webp", "image/gif"}
OFFICE_EXT = {".docx", ".xlsx", ".xlsm", ".pptx"}
MAX_SIDE = 1568              # longest side sent to a model; larger adds cost, not detail
MAX_BYTES = 3_500_000
INLINE_CHARS = 24_000        # per attachment
MAX_IMAGES_PER_MESSAGE = 12

_cache: dict = {}
_lock = threading.Lock()


def sniff(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:2] == b"BM":
        return "image/bmp"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    if data[:4] == b"%PDF":
        return "application/pdf"
    return ""


def is_image(path) -> bool:
    p = Path(path)
    if p.suffix.lower() in IMAGE_EXT:
        return True
    try:
        with p.open("rb") as f:
            return sniff(f.read(16)).startswith("image/")
    except OSError:
        return False


def load_image(path, max_side=MAX_SIDE):
    """Return (mime, bytes) ready to send. Raises ValueError with a clear reason."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        raise ValueError(f"image not found: {p}")
    key = (str(p), st.st_mtime_ns, st.st_size, max_side)
    with _lock:
        if key in _cache:
            return _cache[key]
    raw = p.read_bytes()
    mime = sniff(raw)
    out = None
    try:
        from PIL import Image, ImageOps
    except ImportError:
        Image = None
    if Image is not None:
        try:
            im = Image.open(io.BytesIO(raw))
            rotated = (im.getexif() or {}).get(0x0112, 1) not in (0, 1)
            if mime in NATIVE and not rotated and max(im.size) <= max_side and len(raw) <= MAX_BYTES:
                out = (mime, raw)
            else:
                im = ImageOps.exif_transpose(im)
                if max(im.size) > max_side:
                    im.thumbnail((max_side, max_side), Image.LANCZOS)
                alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
                buf = io.BytesIO()
                im.convert("RGBA" if alpha else "RGB").save(buf, "PNG")
                out = ("image/png", buf.getvalue())
                if len(out[1]) > MAX_BYTES:
                    flat = im.convert("RGBA")
                    bg = Image.new("RGB", flat.size, "white")
                    bg.paste(flat, mask=flat.split()[-1])
                    buf = io.BytesIO()
                    bg.save(buf, "JPEG", quality=88)
                    out = ("image/jpeg", buf.getvalue())
        except Exception as e:
            raise ValueError(f"{p.name} could not be read as an image ({type(e).__name__})")
    elif mime in NATIVE:
        if len(raw) > 5_000_000:
            raise ValueError(f"{p.name} is too large to send without Pillow (pip install pillow)")
        out = (mime, raw)
    if out is None:
        raise ValueError(f"{p.name} is not an image format this install can read (pip install pillow)")
    with _lock:
        if len(_cache) > 24:
            _cache.pop(next(iter(_cache)))
        _cache[key] = out
    return out


def data_url(path) -> str:
    mime, data = load_image(path)
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def digest(path) -> str:
    return hashlib.sha256(load_image(path)[1]).hexdigest()[:24]


# ------------------------------------------------------------------ documents
def pdf_text(path, first=1, last=None):
    """Return (text, page_count). Text is page-tagged."""
    try:
        import pypdf
    except ImportError:
        raise ValueError("PDF reading needs pypdf: pip install pypdf")
    r = pypdf.PdfReader(str(path))
    if r.is_encrypted:
        try:
            ok = r.decrypt("")
        except Exception:
            ok = 0
        if not ok:
            raise ValueError("this PDF is password protected")
    n = len(r.pages)
    first = max(1, int(first or 1))
    last = min(n, int(last or n))
    out = []
    for i in range(first, last + 1):
        try:
            t = (r.pages[i - 1].extract_text() or "").strip()
        except Exception as e:
            t = f"(could not extract: {type(e).__name__})"
        out.append(f"--- page {i} of {n} ---\n{t}")
    return "\n".join(out), n


def pdf_page_images(path, out_dir: Path, first=1, last=None, limit=6):
    """Render pages to PNG files. Returns [] when pypdfium2 is not installed."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(path))
    files = []
    try:
        n = len(doc)
        first = max(1, int(first or 1))
        last = min(n, int(last or n), first + limit - 1)
        for i in range(first, last + 1):
            f = out_dir / f"{Path(path).stem[:60]}-p{i}.png"
            page = doc[i - 1]
            scale = min(2.0, MAX_SIDE / max(page.get_size()))
            page.render(scale=scale).to_pil().save(f)
            files.append(f)
    finally:
        doc.close()
    return files


def office_text(path) -> str:
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".docx":
        import docx
        d = docx.Document(str(p))
        out = [x.text for x in d.paragraphs]
        for t in d.tables:
            out += [" | ".join(c.text for c in r.cells) for r in t.rows]
        return "\n".join(out)
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        out, size = [], 0
        for ws in wb.worksheets:
            out.append(f"--- sheet {ws.title} ---")
            for row in ws.iter_rows(values_only=True):
                if any(v is not None for v in row):
                    line = "\t".join("" if v is None else str(v) for v in row)
                    size += len(line)
                    out.append(line)
                    if size > 400_000:
                        wb.close()
                        return "\n".join(out)
        wb.close()
        return "\n".join(out)
    if ext == ".pptx":
        import pptx
        out = []
        for i, s in enumerate(pptx.Presentation(str(p)).slides, 1):
            out.append(f"--- slide {i} ---")
            for sh in s.shapes:
                if sh.has_text_frame and sh.text_frame.text.strip():
                    out.append(sh.text_frame.text)
                if getattr(sh, "has_table", False) and sh.has_table:
                    out += [" | ".join(c.text for c in r.cells) for r in sh.table.rows]
        return "\n".join(out)
    raise ValueError("not an Office file")


def looks_text(path) -> bool:
    try:
        with Path(path).open("rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        return e.start > len(head) - 4 or sum(b < 9 for b in head) == 0


def kind_of(path) -> str:
    p = Path(path)
    ext = p.suffix.lower()
    if is_image(p):
        return "image"
    if ext == ".pdf":
        return "pdf"
    if ext in OFFICE_EXT:
        return "document"
    if ext in (".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac", ".aac", ".opus"):
        return "audio"
    return "text" if looks_text(p) else "file"


def _clip(t, path):
    if len(t) <= INLINE_CHARS:
        return t
    return (t[:INLINE_CHARS] + f"\n...[{len(t) - INLINE_CHARS} more characters. "
            f"Read the rest with read_file on {path}]")


def build_message(cfg, text: str, attachments) -> dict:
    """Create the history entry for a user message with attached files.

    `content` stays a plain string (every other part of Omni relies on that);
    images travel next to it in `images` and are expanded per provider at send
    time. `_text` keeps what the person really typed, for the UI.
    """
    text = text or ""
    msg = {"role": "user", "content": text}
    if not attachments:
        return msg
    blocks, images, meta = [], [], []
    for a in attachments:
        p = Path(a["path"] if isinstance(a, dict) else a)
        name = (a.get("name") if isinstance(a, dict) else None) or p.name
        kind = kind_of(p)
        meta.append({"name": name, "path": str(p), "kind": kind,
                     "size": p.stat().st_size if p.exists() else 0})
        try:
            if kind == "image":
                load_image(p)
                images.append({"path": str(p), "name": name})
                blocks.append(f"[attached image: {name}] (saved at {p})")
            elif kind == "pdf":
                body, n = pdf_text(p)
                real = "".join(l for l in body.splitlines() if not l.startswith("--- page"))
                if len(real.strip()) < 40 * min(n, 5):
                    pages = pdf_page_images(p, Path(cfg.data_dir) / "uploads" / "_pages")
                    images += [{"path": str(f), "name": f"{name} {f.stem.rsplit('-', 1)[-1]}"} for f in pages]
                    blocks.append(f"[attached PDF: {name}, {n} page(s), scanned; "
                                  f"{len(pages)} page(s) attached as images] (saved at {p})")
                else:
                    blocks.append(f"[attached PDF: {name}, {n} page(s)] (saved at {p})\n{_clip(body, p)}")
            elif kind == "document":
                blocks.append(f"[attached document: {name}] (saved at {p})\n{_clip(office_text(p), p)}")
            elif kind == "text":
                body = p.read_text(encoding="utf-8", errors="replace")
                blocks.append(f"[attached file: {name}] (saved at {p})\n```\n{_clip(body, p)}\n```")
            elif kind == "audio":
                from . import transcribe
                try:
                    r = transcribe.transcribe(cfg, p.read_bytes(), name)
                    blocks.append(f"[attached audio: {name}, transcript follows]\n{r['text']}")
                except Exception as e:
                    blocks.append(f"[attached audio: {name}] (saved at {p}; no transcript: {e})")
            else:
                blocks.append(f"[attached file: {name}] (binary, saved at {p})")
        except Exception as e:
            blocks.append(f"[attached {kind}: {name}] (saved at {p}; could not be read automatically: {e})")
    msg["content"] = (text + "\n\n" if text else "") + "\n\n".join(blocks)
    msg["_text"] = text
    msg["_files"] = meta
    if images:
        msg["images"] = images[:MAX_IMAGES_PER_MESSAGE]
    return msg


def safe_name(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/")) or "file"
    base = "".join(c if (c.isalnum() or c in " ._-()") else "_" for c in base).strip(" .")
    return base[-120:] or "file"
