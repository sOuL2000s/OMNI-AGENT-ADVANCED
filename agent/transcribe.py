# agent/transcribe.py
"""Voice typing without downloading a speech model.

Uses whichever of your existing keys can transcribe, best first:

  Groq    whisper-large-v3        (fast, free tier, 99 languages)
  OpenAI  gpt-transcribe, then gpt-4o-transcribe, then whisper-1
  Gemini  the pool's own model, given the audio directly
  other   any OpenAI-compatible service that lists a whisper/transcribe model

When none is configured the browser's built-in recognition is used instead
(that part lives in the web page). AGENT_STT_MODEL forces one model id.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import urllib.error
import urllib.request
import uuid

from . import llm, logs

MAX_AUDIO = 24 * 1024 * 1024
_GROQ = ["whisper-large-v3", "whisper-large-v3-turbo"]
_OPENAI = ["gpt-transcribe", "gpt-4o-transcribe", "whisper-1"]
_STT_RX = re.compile(r"whisper|transcribe|speech-to-text|\basr\b", re.I)


def _kind(p):
    u = (p.base_url or "").lower()
    if "groq.com" in u:
        return "groq"
    if "api.openai.com" in u:
        return "openai"
    if "generativelanguage.googleapis.com" in u:
        return "gemini"
    return "other"


def engines(cfg) -> list:
    """[(rank, kind, provider, [models])], best first, skipping dead keys."""
    forced = os.environ.get("AGENT_STT_MODEL", "").strip()
    out = []
    for p in cfg.providers.items:
        k = _kind(p)
        if k == "groq":
            models, rank = _GROQ, 0
        elif k == "openai":
            models, rank = _OPENAI, 1
        elif k == "gemini":
            models, rank = [cfg.providers.model_of(p.pool)], 2
        else:
            models, rank = [m for m in (p.models or []) if _STT_RX.search(m) and "live" not in m][:2], 3
        if forced and k != "gemini":
            models = [forced]
        models = [m for m in models if m]
        if models and not (cfg.providers.health.state(p, models[0]) or {}).get("kind") in ("auth", "billing"):
            out.append((rank, k, p, models))
    out.sort(key=lambda e: e[0])
    return out


def status(cfg) -> dict:
    es = engines(cfg)
    if not es:
        return {"ok": False, "reason": "No key that can transcribe. Add a free Groq key for the most accurate "
                                       "voice typing; until then the browser's own recognition is used."}
    _, k, p, models = es[0]
    label = {"groq": "Groq", "openai": "OpenAI", "gemini": "Gemini"}.get(k, p.pool)
    return {"ok": True, "engine": label, "model": models[0]}


def _multipart(fields, name, data, mime):
    b = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    fname = re.sub(r'[^\w.\-]', "_", name) or "audio.wav"
    out.append((f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{fname}"\r\n'
                f"Content-Type: {mime}\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={b}"


def _post(url, headers, body, timeout=90):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def _whisper(p, model, data, name, language, prompt):
    mime = mimetypes.guess_type(name)[0] or "audio/wav"
    fields = {"model": model, "response_format": "json"}
    if language:
        fields["language"] = language.split("-")[0]
    if prompt:
        fields["prompt"] = prompt[:800]
    body, ctype = _multipart(fields, name, data, mime)
    h = llm._headers(p)
    h["Content-Type"] = ctype
    code, text, rh = _post(p.base_url + "/audio/transcriptions", h, body)
    if code != 200:
        raise llm.classify(code, text, rh)
    try:
        return str(json.loads(text).get("text") or "").strip()
    except ValueError:
        return text.strip()


def _gemini(cfg, p, model, data, name, language, prompt):
    fmt = (name.rsplit(".", 1)[-1] if "." in name else "wav").lower()
    ask = ("Transcribe this recording word for word, with punctuation. Reply with the transcript only: no "
           "commentary, no quotation marks, no timestamps. If there is no speech, reply with nothing.")
    if language:
        ask += f" The speaker's language is {language}."
    if prompt:
        ask += f" Names and terms that may occur: {prompt[:500]}"
    msg = llm._attempt(cfg, p, model, {"messages": [{"role": "user", "content": [
        {"type": "text", "text": ask},
        {"type": "input_audio", "input_audio": {"data": base64.b64encode(data).decode(), "format": fmt}}]}]})
    return str(msg.get("content") or "").strip()


# Whisper invents these on silence. Drop them only when they are the whole result.
_GHOST = re.compile(r"^\W*(thank(s| you)( (so|very) much)?( for watching)?|you|bye|subtitles by.*|"
                    r"please subscribe.*|\[?(music|silence|blank_audio)\]?)\W*$", re.I)


def transcribe(cfg, data: bytes, name="speech.wav", language="", prompt="") -> dict:
    if not data:
        raise ValueError("the recording is empty")
    if len(data) > MAX_AUDIO:
        raise ValueError("that recording is over 24 MB; record a shorter one")
    es = engines(cfg)
    if not es:
        raise ValueError(status(cfg)["reason"])
    pm = cfg.providers
    errors = []
    for _, k, p, models in es:
        for m in models:
            if pm.health.state(p, m):
                continue
            try:
                text = (_gemini(cfg, p, m, data, name, language, prompt) if k == "gemini"
                        else _whisper(p, m, data, name, language, prompt))
                if len(data) < 160_000 and _GHOST.match(text):
                    text = ""
                return {"text": text, "engine": p.pool, "model": m}
            except llm.Fail as f:
                errors.append(f"{p.name}/{m}: {f.msg[:140]}")
                logs.warn(f"transcribe: {errors[-1]}")
                if f.scope == "key":
                    pm.health.mark(p, m, f.scope, f.kind, f.cooldown, f.msg)
                    break
                if f.kind in ("rate", "quota"):
                    pm.health.mark(p, m, f.scope, f.kind, f.cooldown, f.msg)
            except Exception as e:
                errors.append(f"{p.name}/{m}: {type(e).__name__}")
                logs.warn(f"transcribe: {p.name}/{m}: {e}")
    raise ValueError("transcription failed: " + ("; ".join(errors[-3:]) or "every speech key is cooling down"))
