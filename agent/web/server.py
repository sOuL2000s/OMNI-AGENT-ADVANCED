# agent/web/server.py
"""Local web UI for Omni (standard library only).

Security model:
  * binds to 127.0.0.1 by default,
  * requires a per-start token (URL once, then HttpOnly SameSite=Strict cookie),
  * checks the Host header (blocks DNS-rebinding),
  * never sends API keys to the browser (only masked tails),
  * refuses a filesystem root as the workspace (it would disable the
    outside-workspace approval guard; secret files are blocked separately
    in agent/safety.py).
  * /api/mcp_registry proxies the official MCP Registry (cached on disk);
    nothing from it is executed until the user clicks "Add & connect".

MCP endpoints (all under /api/mcp):
  GET    /api/mcp           -> {servers: [{name, ready, tools, error, command,
                                            args, url, env_keys, header_keys, enabled}]}
  POST   /api/mcp/add       -> add a new server; start + register tools
  POST   /api/mcp/update    -> edit an existing server; stop + restart
  POST   /api/mcp/delete    -> stop and remove a server (config + memory)
  POST   /api/mcp/start     -> start (already-configured) server
  POST   /api/mcp/stop      -> stop but keep config
  POST   /api/mcp/restart   -> stop + start

Auto model endpoint (new in 2.3):
  POST   /api/pool/auto     -> probe candidates and set main+fallback
                               that actually answer (mirrors /automodel)
"""
import fnmatch
import hmac
import json
import mimetypes
import os
import re
import secrets
import string
import sys
import threading
import time
import webbrowser
import hashlib
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote, unquote

from .. import loop, llm, safety, commands, logs, learning, scheduler, media, checkpoints, transcribe
from ..providers import PRESETS, STRATEGIES
from ..tools import shell as _shell
from ..tools.memory import memory_clear_all


def _find_index() -> Path:
    p = Path(__file__).with_name("index.html")
    if p.exists():
        return p
    base = Path(os.environ.get("OMNI_ROOT", Path.cwd()))
    for cand in (base / "agent" / "web" / "index.html", base / "index.html"):
        if cand.exists():
            return cand
    return p


INDEX = _find_index()
# Windows takes these from the registry, where other programs often break them
# (.js as text/plain), and the browser then refuses to run a previewed page.
for _t, _e in (("text/javascript", ".js"), ("text/javascript", ".mjs"), ("text/css", ".css"), ("text/html", ".html"),
               ("image/svg+xml", ".svg"), ("application/json", ".json"), ("font/woff2", ".woff2"), ("image/webp", ".webp")):
    mimetypes.add_type(_t, _e)
_STATIC = {"/manifest.webmanifest": ("manifest", ""), "/icon-192.png": ("img", "icon-192.png"),
           "/icon-512.png": ("img", "icon-512.png"),
           "/favicon.svg": ("svg", "favicon.svg"), "/favicon-32.png": ("img", "favicon-32.png"),
           "/app.css": ("text/css; charset=utf-8", "app.css"),
           "/app.js": ("text/javascript; charset=utf-8", "app.js"),
           "/temml.min.js": ("text/javascript; charset=utf-8", "temml.min.js"),
           "/schibsted.woff2": ("font/woff2", "schibsted.woff2"),
           "/plexmono.woff2": ("font/woff2", "plexmono.woff2")}
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; "
        "media-src 'self' blob:; font-src 'self'; connect-src 'self'; frame-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# Pages the agent makes run in an opaque origin: they cannot reach Omni's API or cookies.
_PREVIEW_CSP = "sandbox allow-scripts allow-popups allow-forms allow-modals allow-downloads"
SID_RE = re.compile(r"^[a-f0-9]{8,32}$")
MAX_JSON = 5 * 1024 * 1024
MAX_UPLOAD = 50 * 1024 * 1024

MAX_EVENTS = 2000
MAX_POLL_EVENTS = 200
STREAM_COALESCE_SECONDS = 0.1

MAX_RENDER_CHARS = 20000
APPROVAL_TIMEOUT = 900          # you may have stepped away; the task simply waits
QUESTION_TIMEOUT = 3600
DEEP_SEARCH_TIMEOUT = 5.0


def _validate_workspace(new_ws: Path, data_dir: Path) -> None:
    try:
        new_ws = new_ws.resolve()
    except OSError:
        pass
    if new_ws == new_ws.parent:
        raise ValueError(
            "refusing a filesystem root as the workspace "
            "(it would disable the outside-workspace approval guard)")


class Session:
    def __init__(self, cfg, sid, history=None):
        self.cfg, self.id = cfg, sid
        self.history = history or loop.new_history(cfg)
        self.events = deque(maxlen=MAX_EVENTS)
        self._seq = 0
        self.cond = threading.Condition()
        self.busy = False
        self.started_at = 0.0
        self.stage = "idle"
        self.cancel = threading.Event()
        self.auto = bool(getattr(cfg, "auto_approve", False))
        self.approvals = {}
        self.allowed_tools = set()
        self.touched = time.time()
        self.deleted = False
        self._title = self._load_title()
        self._stream_buf = {}
        self._stream_last = {}
        self.mode = "ask"
        self.effort = ""
        self.inbox = []
        self.live = ""
        self.sign = lambda path: ""

    @property
    def file(self):
        d = self.cfg.data_dir / "sessions"
        d.mkdir(exist_ok=True)
        return d / f"{self.id}.json"

    @property
    def meta_file(self):
        return self.file.with_suffix(".meta.json")

    def _load_title(self) -> str:
        try:
            if self.meta_file.exists():
                d = json.loads(self.meta_file.read_text(encoding="utf-8"))
                return str(d.get("title") or "")[:80]
        except Exception:
            pass
        return ""

    def set_title(self, text: str):
        self._title = (text or "").strip()[:80]
        try:
            self.meta_file.write_text(json.dumps({"title": self._title}), encoding="utf-8")
        except Exception:
            pass

    def title(self):
        if self._title:
            return self._title
        for m in self.history:
            if loop.is_request(m):
                return " ".join(str(m.get("_text") or m.get("content", "")).split())[:60] or "Attached files"
        return "New chat"

    def files_view(self, files):
        """Attachment list as the browser may see it (signed links, no raw access)."""
        return [{"name": f.get("name"), "kind": f.get("kind", "image"), "size": f.get("size", 0),
                 "path": f.get("path"), "url": self.sign(f["path"]) if f.get("path") else ""} for f in files or []]

    def emit(self, kind, text="", **extra):
        with self.cond:
            if kind == "assistant_delta":
                self.live += text
            elif kind in ("assistant", "assistant_reset", "final", "tool", "error", "done"):
                self.live = ""
            if kind == "tool_image":
                extra["url"] = self.sign(extra.pop("path"))
            if extra.get("files") and kind == "user":
                extra["files"] = self.files_view(extra["files"])
            if kind in ("tool_stream", "assistant_delta", "thinking_delta"):
                sid = extra.get("id") if kind == "tool_stream" else extra.setdefault("id", "_asst")
                if sid is not None:
                    if self.events:
                        last = self.events[-1]
                        # Never merge into an event a client has already
                        # received: the appended text would be invisible to
                        # it (its cursor is already past that _seq).
                        if (last.get("type") == kind
                                and last.get("id") == sid
                                and not last.get("_sent")
                                and time.time() - last.get("_t", 0) < STREAM_COALESCE_SECONDS):
                            last["text"] += text
                            last["_t"] = time.time()
                            self.cond.notify_all()
                            return
                    extra["_t"] = time.time()

            if kind == "tool_result":
                sid = extra.get("id")
                if sid in self._stream_buf and self._stream_buf[sid]:
                    pending = "".join(self._stream_buf.pop(sid))
                    self._seq += 1
                    self.events.append({"type": "tool_stream", "text": pending,
                                        "id": sid, "_seq": self._seq, "_t": time.time()})
                    self._stream_last.pop(sid, None)

            self._seq += 1
            payload = {"type": kind, "text": text, "_seq": self._seq, **extra}
            if kind in ("assistant", "final") and "idx" not in extra:
                payload["idx"] = max(0, len(self.history) - 1)
            self.events.append(payload)
            self.cond.notify_all()

    def poll(self, after, wait):
        with self.cond:
            if self._seq <= after and wait > 0:
                self.cond.wait(wait)
            if after < 0:
                after = 0
            chunk = [e for e in self.events if e["_seq"] > after][:MAX_POLL_EVENTS]
            if chunk and chunk[-1]["_seq"] < self._seq:
                # Far behind: skip purely cosmetic live-stream chunks (the
                # finished tool result / final answer carries the full text).
                chunk = [e for e in chunk if e.get("type") not in ("tool_stream", "assistant_delta", "thinking_delta")]
            nxt = chunk[-1]["_seq"] if chunk else after
            for e in chunk:
                e["_sent"] = True
            return (
                [{k: v for k, v in e.items() if k not in ("_t", "_sent")} for e in chunk],
                nxt,
            )

    def save(self):
        if self.deleted:
            return
        try:
            self.file.write_text(json.dumps(self.history, ensure_ascii=False),
                                 encoding="utf-8")
        except Exception:
            pass

    # ---- compaction archive: the model forgets old turns, the user does not
    @property
    def archive_file(self):
        return self.file.with_suffix(".archive.json")

    def _load_archive(self):
        try:
            return json.loads(self.archive_file.read_text(encoding="utf-8"))
        except Exception:
            return []

    def archive(self, dropped, summary=""):
        try:
            arch = self._load_archive()
            for m in dropped:
                m = dict(m)
                if isinstance(m.get("content"), str) and len(m["content"]) > 6000:
                    m["content"] = m["content"][:6000] + "…"
                arch.append(m)
            arch = arch[-3000:]
            self.archive_file.write_text(json.dumps(arch, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _turn_changes(self, turn):
        if not turn:
            return []
        try:
            files = checkpoints.changes(self.cfg, self.id, turn, with_diff=False)
        except Exception:
            files = []
        return [{"type": "changes", "text": "", "turn": turn, "files": files}] if files else []

    def _render_list(self, msgs, offset=None):
        out, turn = [], None
        for j, m in enumerate(msgs):
            i = None if offset is None else j + offset
            extra = {} if i is None else {"idx": i}
            r = m.get("role")
            if m.get("_internal") or m.get("_draft"):
                continue
            if m.get("_tool_images"):
                for im in m.get("images") or []:
                    out.append({"type": "tool_image", "text": im.get("name"), "url": self.sign(im["path"])})
                continue
            if r == "user":
                if m.get("_turn"):
                    out += self._turn_changes(turn)
                    turn = m["_turn"]
                txt = str(m.get("_text", m.get("content", "")))
                if m.get("_summary") or txt.startswith("[Conversation summary"):
                    out.append({"type": "notice", "text": "↪ earlier messages were summarised for the model to save context"})
                    continue
                out.append({"type": "user", "text": self._clip(txt), "files": self.files_view(m.get("_files")), **extra})
            elif r == "assistant":
                calls = m.get("tool_calls") or []
                if m.get("content"):
                    out.append({"type": "assistant" if calls else "final",
                                "text": self._clip(m["content"]), **extra})
                for c in calls:
                    fn = c.get("function", {})
                    out.append({"type": "tool", "name": fn.get("name"),
                                "text": fn.get("arguments", ""),
                                "id": c.get("id"), **extra})
            elif r == "tool":
                t = str(m.get("content", ""))
                out.append({"type": "tool_result", "text": t[:1500],
                            "id": m.get("tool_call_id"),
                            "ok": not t.startswith("ERROR"), **extra})
        if not self.busy:
            out += self._turn_changes(turn)
        return out

    def render(self):
        out = []
        arch = self._load_archive()
        if arch:
            out += self._render_list(arch)
            out.append({"type": "notice", "text": "↪ conversation compacted here — the model now works from a summary"})
        out += self._render_list(self.history[1:], offset=1)
        return out

    def full_tool_result(self, call_id: str):
        for m in self.history:
            if m.get("role") == "tool" and m.get("tool_call_id") == call_id:
                return str(m.get("content", ""))
        return None

    @staticmethod
    def _clip(text):
        s = str(text)
        if len(s) <= MAX_RENDER_CHARS:
            return s
        return (s[:MAX_RENDER_CHARS]
                + f"\n…[+{len(s) - MAX_RENDER_CHARS} chars — full text is in this chat's history]")

    def stop(self):
        self.cancel.set()
        try:
            _shell.kill_all(self.cancel)
        except Exception:
            pass
        for rec in list(self.approvals.values()):
            rec["allow"] = False
            rec["event"].set()
        self.inbox.clear()
        with self.cond:
            self.cond.notify_all()


class App:
    def __init__(self, cfg, token, hosts):
        self.cfg, self.token, self.hosts = cfg, token, hosts
        self.sessions = {}
        self.lock = threading.Lock()
        self.mcp_lock = threading.RLock()
        self.previews = {}             # token -> folder Path, or (html, mime)
        self.gateway = None            # set by serve() when the gateway is running

    # ---- links that need no cookie lookup but cannot be forged
    def sign(self, path) -> str:
        path = str(path)
        sig = hmac.new(self.token.encode(), path.encode(), hashlib.sha256).hexdigest()[:32]
        return f"/api/media?p={quote(path)}&s={sig}"

    def preview(self, path=None, content=None, kind="html") -> str:
        """Publish a page for the sandboxed preview frame and return its URL."""
        tok = secrets.token_urlsafe(18)
        while len(self.previews) > 60:
            self.previews.pop(next(iter(self.previews)))
        if path is not None:
            p = Path(path)
            for k, v in self.previews.items():          # reuse, so reload keeps its address
                if v == p.parent:
                    return f"/preview/{k}/{quote(p.name)}"
            self.previews[tok] = p.parent
            return f"/preview/{tok}/{quote(p.name)}"
        if kind == "svg":
            content = f"<!doctype html><meta charset=utf-8><style>body{{margin:0;display:grid;place-items:center;min-height:100vh;background:#fff}}svg{{max-width:96vw;max-height:96vh}}</style>{content}"
        elif kind == "mermaid":
            safe = content.replace("&", "&amp;").replace("<", "&lt;")
            content = ("<!doctype html><meta charset=utf-8><style>body{margin:0;padding:24px;background:#fff;font:14px system-ui}"
                       "pre{text-align:center}</style><pre class=mermaid>" + safe + "</pre><script type=module>"
                       "try{const m=(await import('https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs')).default;"
                       "m.initialize({startOnLoad:false});await m.run()}catch(e){document.body.insertAdjacentHTML('afterbegin',"
                       "'<p>The diagram could not be drawn. It needs an internet connection, and valid Mermaid text.</p>')}</script>")
        self.previews[tok] = (content, "text/html; charset=utf-8")
        return f"/preview/{tok}/"

    def session(self, sid, create=True):
        if not SID_RE.match(sid or ""):
            raise ValueError("bad session id")
        with self.lock:
            s = self.sessions.get(sid)
            if s is None:
                f = self.cfg.data_dir / "sessions" / f"{sid}.json"
                hist = None
                if f.exists():
                    try:
                        hist = json.loads(f.read_text(encoding="utf-8"))
                    except Exception:
                        hist = None
                elif not create:
                    raise KeyError(sid)
                s = self.sessions[sid] = Session(self.cfg, sid, hist)
                s.sign = self.sign
            s.touched = time.time()
            return s

    def set_workspace(self, path: str) -> Path:
        new_ws = Path(path).expanduser().resolve()
        if not new_ws.is_dir():
            raise ValueError(f"not a directory: {new_ws}")
        _validate_workspace(new_ws, self.cfg.data_dir)
        self.cfg.workspace = new_ws
        with self.lock:
            for s in self.sessions.values():
                if s.history and s.history[0].get("role") == "system":
                    s.history[0]["content"] = loop.system_prompt(self.cfg)
                    s.save()
        return new_ws

    def run_chat(self, sess, text, message=None):
        def ask(action, tool_name=None):
            if sess.auto:
                return True
            if tool_name and tool_name in sess.allowed_tools:
                return True
            aid = secrets.token_hex(4)
            rec = {"action": action, "event": threading.Event(),
                   "allow": False, "remember": False, "tool": tool_name}
            sess.approvals[aid] = rec
            sess.emit("approval", action, id=aid, tool=tool_name)
            deadline = time.time() + APPROVAL_TIMEOUT
            while time.time() < deadline:
                if rec["event"].wait(0.25):
                    break
                if sess.cancel.is_set():
                    rec["allow"] = False
                    break
            sess.approvals.pop(aid, None)
            if rec["remember"] and tool_name:
                sess.allowed_tools.add(tool_name)
            sess.emit("approval_done", "", id=aid, allow=bool(rec["allow"]))
            return bool(rec["allow"])

        def ask_question(question, options, multi):
            aid = secrets.token_hex(4)
            rec = {"action": question, "event": threading.Event(), "allow": False, "remember": False,
                   "tool": None, "options": options, "multi": multi, "answer": None, "question": True}
            sess.approvals[aid] = rec
            sess.emit("question", question, id=aid, options=options, multi=multi)
            deadline = time.time() + QUESTION_TIMEOUT
            while time.time() < deadline and not rec["event"].wait(0.25):
                if sess.cancel.is_set():
                    break
            sess.approvals.pop(aid, None)
            sess.emit("question_done", rec["answer"] or "", id=aid)
            return rec["answer"]

        def take_inbox():
            got, sess.inbox[:] = list(sess.inbox), []
            return got

        sess.started_at = time.time()
        sess.stage = "Thinking"

        after_final = []

        def _emit_and_track(kind, text="", **extra):
            if kind == "changes":            # shown under the answer, not above it
                after_final.append(extra)
                return
            if kind == "progress":
                sess.stage = extra.get("title") or text or "Working"
            elif kind == "tool":
                sess.stage = f"Running {extra.get('name', 'tool')}"
            elif kind == "assistant":
                sess.stage = "Composing answer"
            sess.emit(kind, text, **extra)

        def work():
            try:
                try:
                    safety.set_approver(lambda action, tool=None: ask(action, tool))
                except TypeError:
                    safety.set_approver(ask)
                safety.set_asker(ask_question)
                try:
                    final = loop.run(self.cfg, sess.history, text,
                                     on_event=_emit_and_track, cancel=sess.cancel,
                                     session_id=sess.id, on_archive=sess.archive, message=message,
                                     mode="plan" if sess.mode == "plan" else "ask",
                                     effort=sess.effort or None, inbox=take_inbox)
                    final_idx = len(sess.history) - 1 if sess.history else None
                    try:
                        # An [error] result was already shown as an error card.
                        if not str(final).startswith("[error]"):
                            sess.emit("final", final, idx=final_idx)
                        for x in after_final:
                            sess.emit("changes", "", **x)
                    except Exception:
                        pass
                except llm.LLMError as e:
                    # Soft, non-technical message. Details are already in the log.
                    try:
                        sess.emit("error", str(e))
                    except Exception:
                        pass
                except Exception as e:
                    # Log the traceback, show the user something kind.
                    logs.error(f"chat run crashed: {type(e).__name__}: {e}")
                    try:
                        sess.emit("error",
                                  "Something went wrong while handling this request. "
                                  "Please try again.")
                    except Exception:
                        pass
            finally:
                try:
                    safety.set_approver(None)
                    safety.set_asker(None)
                except Exception:
                    pass
                sess.busy = False
                sess.stage = "idle"
                sess.save()
                late = take_inbox()            # typed in the last instant: do not lose it
                if late and not sess.cancel.is_set():
                    sess.busy = True
                    m = late[0]
                    for extra in late[1:]:
                        m["content"] += "\n\n" + extra["content"]
                        m["_text"] = m.get("_text", "") + "\n\n" + extra.get("_text", extra["content"])
                    sess.emit("user", m.get("_text", m["content"]), idx=len(sess.history), steer=True, files=m.get("_files"))
                    self.run_chat(sess, m.get("_text", m["content"]), m)
                    return
                try:
                    sess.emit("done")
                except Exception:
                    pass
                self._auto_title(sess)

        threading.Thread(target=work, daemon=True).start()

    def _auto_title(self, sess):
        """Name a new chat once, with a tiny request. Failures are silent."""
        if not getattr(self.cfg, "auto_title", False) or sess._title or sess.deleted:
            return
        first = next((m for m in sess.history if loop.is_request(m)), None)
        if first is None:
            return
        try:
            msg, _ = llm.chat_ex(self.cfg, [
                {"role": "system", "content": "Write a title for a chat, 3 to 6 words, in the language of the message, "
                                              "sentence case, no quotes, no full stop. Reply with the title only."},
                {"role": "user", "content": str(first.get("_text") or first["content"])[:1500]}],
                notify=lambda *_: None, cancel=sess.cancel, effort="low", patience=0)
            title = " ".join((msg.get("content") or "").split()).strip("\"'.*# ")
            if 2 < len(title) <= 80:
                sess.set_title(title)
                sess.emit("title", title)
        except Exception:
            pass

    # ------------------------------------------------------------------ MCP

    def _mcp_config_path(self) -> Path:
        return self.cfg.data_dir / "mcp.json"

    def _mcp_read_config(self) -> dict:
        p = self._mcp_config_path()
        if not p.exists():
            return {"servers": {}}
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            return {"servers": {}}
        if not isinstance(data, dict):
            return {"servers": {}}
        data.setdefault("servers", {})
        return data

    def _mcp_write_config(self, data: dict) -> None:
        p = self._mcp_config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def mcp_state(self) -> list:
        mcp = getattr(self.cfg, "mcp", None)
        rows = []
        cfg_servers = self._mcp_read_config().get("servers", {})
        seen = set()
        if mcp:
            for name, srv in mcp.servers.items():
                seen.add(name)
                spec = cfg_servers.get(name, {}) or {}
                rows.append({
                    "name": name,
                    "ready": bool(srv.ready),
                    "tools": len(srv.tools or []),
                    "tool_names": [t.get("name") for t in (srv.tools or [])
                                   if isinstance(t, dict)],
                    "error": srv.last_error,
                    "command": " ".join(getattr(srv, "cmd", []) or []),
                    "args": list(getattr(srv, "cmd", [])[1:] if getattr(srv, "cmd", None) else []),
                    "url": getattr(srv, "url", "") or "",
                    "env_keys": sorted((spec.get("env") or {}).keys()),
                    "header_keys": sorted((spec.get("headers") or {}).keys()),
                    "enabled": spec.get("enabled", True),
                    "transport": "http" if getattr(srv, "transport", "stdio") == "http" else "stdio",
                })
        for name, spec in cfg_servers.items():
            if name in seen or not isinstance(spec, dict):
                continue
            rows.append({
                "name": name,
                "ready": False,
                "tools": 0,
                "tool_names": [],
                "error": "not loaded (start it to use it)",
                "command": spec.get("command") or "",
                "args": list(spec.get("args") or []),
                "url": spec.get("url") or "",
                "env_keys": sorted((spec.get("env") or {}).keys()),
                "header_keys": sorted((spec.get("headers") or {}).keys()),
                "enabled": spec.get("enabled", True),
                "transport": "http" if spec.get("url") else "stdio",
            })
        return rows

    def _mcp_reload_tools(self):
        from ..tools import mcp_bridge
        mcp_bridge._registered_for = None
        try:
            mcp_bridge.register(self.cfg)
        except Exception:
            pass

    def mcp_add(self, spec: dict) -> dict:
        from .. import mcp_admin
        return mcp_admin.add_server(
            self.cfg, getattr(self.cfg, "mcp", None), spec, lock=self.mcp_lock,
        )

    def mcp_update(self, old_name: str, spec: dict) -> dict:
        from .. import mcp_admin
        return mcp_admin.update_server(
            self.cfg, getattr(self.cfg, "mcp", None), old_name, spec,
            lock=self.mcp_lock,
        )

    def mcp_delete(self, name: str) -> None:
        from .. import mcp_admin
        mcp_admin.delete_server(
            self.cfg, getattr(self.cfg, "mcp", None), name, lock=self.mcp_lock,
        )

    def mcp_start(self, name: str) -> dict:
        from .. import mcp_admin
        return mcp_admin.start_server(
            self.cfg, getattr(self.cfg, "mcp", None), name,
        )

    def mcp_stop(self, name: str) -> None:
        from .. import mcp_admin
        mcp_admin.stop_server(
            self.cfg, getattr(self.cfg, "mcp", None), name,
        )

    def state(self, lite=False):
        pm = self.cfg.providers
        pools = pm.summary()
        if lite:
            pools = [{
                **{k: v for k, v in p.items() if k != "keys"},
                "keys": [{k: v for k, v in key.items() if k != "models"} for key in p["keys"]],
            } for p in pools]
        return {
            "workspace": str(self.cfg.workspace),
            "home": str(self.cfg.home) if self.cfg.home else "",
            "strategy": pm.strategy,
            "strategies": list(STRATEGIES),
            "max_wait": pm.max_wait,
            "pools": pools,
            "load_error": pm.load_error,
            "presets": [{"name": k, "base_url": v[0], "model": v[1]} for k, v in PRESETS.items()],
            "auto_approve_env": self.cfg.auto_approve,
            "strict": self.cfg.strict,
            "reflect": bool(getattr(self.cfg, "reflect", True)),
            "shell_bg_default": _shell.default_background(),
            "model_mode": pm.model_mode,
            "effort": getattr(self.cfg, "effort", "balanced"),
            "voice": transcribe.status(self.cfg),
            "vision": [llm.sees(p["pool"], p["model"]) for p in pools],
            "mcp": self.mcp_state(),
            "mcp_load_errors": list(getattr(self.cfg.mcp, "load_errors", [])) if self.cfg.mcp else [],
        }

    def search_sessions(self, query: str, limit: int = 40) -> list:
        d = self.cfg.data_dir / "sessions"
        out = []
        if not d.exists():
            return out
        q = (query or "").strip().lower()
        cands = []
        for f in d.glob("*.json"):
            if f.name.endswith((".meta.json", ".archive.json")):
                continue
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            cands.append((mtime, f))
        cands.sort(reverse=True)
        for mtime, f in cands:
            sid = f.stem
            s = self.sessions.get(sid)
            if s:
                title = s.title()
                busy = s.busy
            else:
                title = ""
                meta = f.with_suffix(".meta.json")
                if meta.exists():
                    try:
                        title = str(json.loads(meta.read_text(encoding="utf-8")).get("title") or "")
                    except Exception:
                        title = ""
                if not title:
                    try:
                        hist = json.loads(f.read_text(encoding="utf-8"))
                        title = next((" ".join(str(m.get("_text") or m.get("content", "")).split())[:60] or "Attached files"
                                      for m in hist if loop.is_request(m)), "")
                    except Exception:
                        title = ""
                busy = False
            if not title:
                continue
            if q and q not in title.lower():
                try:
                    if q not in f.read_text(encoding="utf-8").lower():
                        continue
                except OSError:
                    continue
            out.append({"id": sid, "title": title, "mtime": int(mtime), "busy": bool(busy)})
            if len(out) >= limit:
                break
        return out

    def probe(self, names):
        pm, out = self.cfg.providers, []
        for n in names:
            p = pm.get(n)
            ok, kind, text = llm.probe(self.cfg, p)
            out.append({"name": n, "ok": ok, "kind": kind, "text": text})
        return out


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "OmniUI/4.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", ctype="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            elif isinstance(body, str):
                body = body.encode()
            if code >= 400:
                self.close_connection = True
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if not any(k == "Cache-Control" for k, _ in extra):
                self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _err(self, code, msg):
            self._send(code, {"error": msg})

        def _cookie_ok(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "omni_token" and hmac.compare_digest(v, app.token):
                    return True
            return False

        def _host_ok(self):
            if not app.hosts:
                return True
            return (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower() in app.hosts

        def _body(self, limit=MAX_JSON):
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("request too large")
            return self.rfile.read(n) if n else b""

        def _json_body(self):
            raw = self._body()
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8-sig"))

        def _static(self, path):
            """Public, non-secret assets (PWA manifest + icons) so 'Add to home screen' works."""
            kind, name = _STATIC[path]
            if kind == "manifest":
                body = json.dumps({
                    "name": "Omni Agent", "short_name": "Omni", "start_url": "/", "scope": "/",
                    "display": "standalone", "background_color": "#1c1e26", "theme_color": "#1b1e2b",
                    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
                }).encode()
                return self._send(200, body, "application/manifest+json")
            f = INDEX.parent / name
            if not f.exists():
                return self._err(404, "not found")
            ctype = {"svg": "image/svg+xml", "img": "image/png"}.get(kind, kind)
            long = ctype.startswith(("image/", "font/")) or "temml" in name
            return self._send(200, f.read_bytes(), ctype,
                              [("Cache-Control", "public, max-age=86400" if long else "no-cache")])

        def _preview(self, path):
            """Files for the sandboxed preview frame. The random token is the permission."""
            _, _, tok, rel = (path.split("/", 3) + [""])[:4]
            item = app.previews.get(tok)
            if item is None:
                return self._err(404, "this preview has expired; open it again")
            extra = [("Content-Security-Policy", _PREVIEW_CSP), ("Referrer-Policy", "no-referrer")]
            if isinstance(item, tuple):
                return self._send(200, item[0], item[1], extra)
            p = (item / unquote(rel)).resolve()
            if item.resolve() not in p.parents or not p.is_file() or safety._is_secret(p, app.cfg.data_dir.resolve()) \
                    or any(x.startswith(".") for x in p.relative_to(item.resolve()).parts):
                return self._err(404, "not found")
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            self._send(200, p.read_bytes(), ctype, extra)

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def _route(self, method):
            try:
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if not self._host_ok():
                    return self._err(403, "bad host")
                if u.path == "/" and method == "GET":
                    t = q.get("token", "")
                    if t and hmac.compare_digest(t, app.token):
                        return self._send(302, b"", "text/plain", [
                            ("Location", "/"),
                            ("Set-Cookie", f"omni_token={app.token}; Path=/; HttpOnly; SameSite=Strict")])
                    if not self._cookie_ok():
                        return self._send(401, "Open the exact link printed in the terminal when you ran:  omni ui\n",
                                          "text/plain; charset=utf-8")
                    return self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8",
                                      [("Content-Security-Policy", _CSP), ("Referrer-Policy", "no-referrer")])
                if method == "GET" and u.path.startswith("/preview/"):
                    return self._preview(u.path)
                if method == "GET" and u.path in _STATIC:
                    return self._static(u.path)
                if not u.path.startswith("/api/"):
                    return self._err(404, "not found")
                if not self._cookie_ok():
                    return self._err(401, "not authorised - open the link from the terminal again")
                if method == "POST" and self.headers.get("X-Omni") != "1":
                    return self._err(403, "missing header")
                fn = getattr(self, "api_" + u.path[5:].replace("/", "_"), None)
                if not fn or method != getattr(fn, "method", "POST"):
                    return self._err(404, "no such endpoint")
                fn(q)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except KeyError as e:
                self._err(404, f"unknown: {e}")
            except (ValueError, llm.LLMError, json.JSONDecodeError) as e:
                self._err(400, str(e))
            except Exception as e:
                self._err(500, f"{type(e).__name__}: {e}")

        # ---- reads
        def api_state(self, q):
            lite = q.get("lite") == "1"
            self._send(200, app.state(lite=lite))
        api_state.method = "GET"

        def api_models(self, q):
            pool = q.get("pool", "")
            pm = app.cfg.providers
            try:
                ids = llm.list_models(app.cfg, pool, force=q.get("refresh") == "1")
                cur = pm.model_of(pool)
                self._send(200, {"models": ids, "listed": cur in ids if cur else None})
            except llm.LLMError as e:
                self._send(200, {"models": [], "listed": None, "note": str(e)})
        api_models.method = "GET"

        def api_poll(self, q):
            s = app.session(q.get("session", ""), create=False)
            after = int(q.get("after", 0))
            evs, nxt = s.poll(after, min(float(q.get("wait", 15)), 25))
            self._send(200, {"events": evs, "next": nxt, "busy": s.busy})
        api_poll.method = "GET"

        def api_history(self, q):
            s = app.session(q.get("session", ""))
            pending = [{"id": k, "action": v["action"], "tool": v.get("tool"), "question": bool(v.get("question")),
                        "options": v.get("options"), "multi": v.get("multi")}
                       for k, v in s.approvals.items()]
            elapsed = int(time.time() - s.started_at) if (s.busy and s.started_at) else 0
            self._send(200, {"items": s.render(), "cursor": s._seq,
                             "busy": s.busy, "pending": pending,
                             "auto": s.auto, "strict": app.cfg.strict,
                             "allowed_tools": sorted(s.allowed_tools),
                             "title": s.title(),
                             "elapsed": elapsed,
                             "stage": s.stage, "live": s.live,
                             "mode": "auto" if s.auto else s.mode,
                             "effort": s.effort or getattr(app.cfg, "effort", "balanced")})
        api_history.method = "GET"

        def api_tool_result(self, q):
            s = app.session(q.get("session", ""))
            cid = q.get("id", "")
            if not cid:
                return self._err(400, "id is required")
            text = s.full_tool_result(cid)
            if text is None:
                return self._err(404, "no such tool call in this session")
            self._send(200, text, "text/plain; charset=utf-8")
        api_tool_result.method = "GET"

        def api_sessions(self, q):
            query = q.get("q", "")
            if query:
                out = app.search_sessions(query, limit=200)
            else:
                out = app.search_sessions("", limit=40)
            self._send(200, out)
        api_sessions.method = "GET"

        def api_files(self, q):
            from ..tools.files import _prune
            ws, out, start = app.cfg.workspace, [], time.time()
            want = q.get("q", "").lower()
            for root, dirs, files in os.walk(ws):
                dirs[:] = sorted(d for d in dirs if not _prune(Path(root) / d))
                for n in sorted(files):
                    rel = os.path.relpath(os.path.join(root, n), ws).replace(os.sep, "/")
                    if n.startswith(".") or (want and want not in rel.lower()):
                        continue
                    try:
                        st = os.stat(os.path.join(root, n))
                    except OSError:
                        continue
                    out.append({"path": rel, "size": st.st_size, "mtime": int(st.st_mtime)})
                if len(out) >= 500 or time.time() - start > 4:   # the workspace may be a whole home folder
                    break
            out.sort(key=lambda f: (f["path"].count("/"), f["path"].lower()))
            self._send(200, out[:500])
        api_files.method = "GET"

        def api_file(self, q):
            p = (app.cfg.workspace / q.get("path", "")).resolve()
            if app.cfg.workspace not in p.parents or not p.is_file():
                return self._err(404, "no such file")
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            inline = q.get("inline") == "1" and (
                ctype.startswith("text/") or ctype.startswith("image/")
                or ctype in ("application/json", "application/xml",
                             "application/javascript"))
            disp = "inline" if inline else "attachment"
            self._send(200, p.read_bytes(), ctype,
                       [("Content-Disposition",
                         f"{disp}; filename*=UTF-8''{quote(p.name)}"),
                        # A page from the workspace must not run as part of Omni's own UI.
                        ("Content-Security-Policy", _PREVIEW_CSP)])
        api_file.method = "GET"

        # ---- chat
        def api_chat(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            text = (b.get("text") or "").strip()
            files = self._own_uploads(s, b.get("files"))
            if not text and not files:
                raise ValueError("empty message")
            if s.busy and not b.get("steer"):
                return self._err(409, "this chat is still working")
            if not app.cfg.providers.items:
                raise ValueError("No API keys yet - open the Keys panel and add one.")
            from .. import usercommands
            msg = media.build_message(app.cfg, text, files)
            full = usercommands.expand(app.cfg, text)
            if full != text:
                msg["content"] = full + msg["content"][len(text):]
                msg["_text"] = text
            if s.busy:
                s.inbox.append(msg)
                return self._send(200, {"ok": True, "queued": True})
            if b.get("mode") in ("ask", "plan", "auto"):
                s.mode, s.auto = b["mode"], b["mode"] == "auto"
            if b.get("effort") in loop.EFFORTS:
                s.effort = b["effort"]
            s.cancel.clear()
            s.busy = True
            user_idx = len(s.history)
            s.emit("user", text, idx=user_idx, files=msg.get("_files"))
            cursor = s._seq
            app.run_chat(s, text or "See the attached files.", msg)
            self._send(200, {"ok": True, "cursor": cursor, "user_idx": user_idx})

        def _own_uploads(self, s, files):
            """Only files this chat really uploaded can be attached by the browser."""
            out, root = [], (app.cfg.data_dir / "uploads" / s.id).resolve()
            for f in (files or [])[:20]:
                p = Path(str((f or {}).get("path") or "")).resolve()
                if root in p.parents and p.is_file():
                    out.append({"path": str(p), "name": str(f.get("name") or p.name)[:160]})
            return out

        def _rerun(self, s, idx, text=None):
            """Restart the chat from message `idx`, optionally with new words."""
            old = s.history[idx]
            files = old.get("_files")
            text = old.get("_text", old["content"]) if text is None else text
            msg = media.build_message(app.cfg, text, files) if (files or text != old.get("_text", old["content"])) \
                else {k: v for k, v in old.items() if k != "_turn"}
            s.history = s.history[:idx]
            s.save()
            s.cancel.clear()
            s.busy = True
            s.emit("user", text, idx=idx, files=msg.get("_files"))
            cursor = s._seq
            app.run_chat(s, text or "See the attached files.", msg)
            self._send(200, {"ok": True, "cursor": cursor})

        def api_chat_retry(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            if s.busy:
                return self._err(409, "this chat is still working")
            idx = -1
            for i in range(len(s.history) - 1, -1, -1):
                if loop.is_request(s.history[i]):
                    idx = i
                    break
            if idx == -1:
                return self._err(400, "nothing to retry")
            self._rerun(s, idx)

        def api_chat_edit(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            if s.busy:
                return self._err(409, "this chat is still working")
            idx, text = b.get("index"), (b.get("text") or "").strip()
            if idx is None or not (0 <= idx < len(s.history)):
                return self._err(400, "invalid index")
            if s.history[idx].get("role") != "user":
                return self._err(400, "you can only edit user messages")
            if not text:
                return self._err(400, "empty message")
            self._rerun(s, idx, text)

        def api_chat_compact(self, q):
            s = app.session(self._json_body().get("session", ""))
            if s.busy:
                return self._err(409, "this chat is still working")
            from .. import context as _ctx
            before = _ctx.total_chars(s.history)
            res = _ctx.compress(app.cfg, s.history, force=True, notify=lambda *_: None)
            if not res:
                return self._send(200, {"note": "This chat is still short; there is nothing to summarise."})
            if res.get("dropped"):
                s.archive(res["dropped"], res.get("summary", ""))
            s.save()
            self._send(200, {"note": f"Summarised: {before // 1000}k characters became {_ctx.total_chars(s.history) // 1000}k."})

        def api_stop(self, q):
            s = app.session(self._json_body().get("session", ""))
            s.stop()
            logs.notice(f"session {s.id}: stop requested by user")
            self._send(200, {"ok": True})

        def api_approve(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            rec = s.approvals.get(b.get("id"))
            if rec:
                rec["allow"] = bool(b.get("allow"))
                rec["remember"] = bool(b.get("remember"))
                rec["event"].set()
            self._send(200, {"ok": bool(rec)})

        def api_auto(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            s.auto = bool(b.get("on"))
            self._send(200, {"auto": s.auto})

        def api_strict(self, q):
            b = self._json_body()
            app.cfg.strict = bool(b.get("on"))
            self._send(200, {"strict": app.cfg.strict})

        def api_shell_bg(self, q):
            b = self._json_body()
            if "on" in b:
                _shell.set_default_background(bool(b["on"]))
            self._send(200, {"on": _shell.default_background()})

        def api_session_delete(self, q):
            sid = self._json_body().get("session", "")
            s = app.session(sid)
            s.stop()
            s.deleted = True
            app.sessions.pop(sid, None)
            checkpoints.forget(app.cfg, sid)
            import shutil
            shutil.rmtree(app.cfg.data_dir / "uploads" / sid, ignore_errors=True)
            for f in (s.file, s.meta_file, s.archive_file):
                try:
                    f.unlink()
                except FileNotFoundError:
                    pass
            try:
                from ..tools.memory import forget_session
                forget_session(app.cfg, sid)
            except Exception:
                pass
            self._send(200, {"ok": True})

        def api_session_rename(self, q):
            b = self._json_body()
            sid = b.get("session", "")
            title = (b.get("title") or "").strip()
            if not title:
                raise ValueError("title is empty")
            s = app.session(sid)
            s.set_title(title)
            self._send(200, {"ok": True, "title": s.title()})

        def api_memory_delete(self, q):
            b = self._json_body()
            qs = (b.get("query") or "").strip()
            if not qs:
                raise ValueError("query is required")
            kind = (b.get("kind") or "").strip().lower()
            from ..tools.memory import memory_delete as _mem_del
            from ..tools.memory import memory_delete_fact as _fact_del

            if kind == "fact":
                result = _fact_del(app.cfg, qs)
            else:
                result = _mem_del(app.cfg, qs)
                if result.startswith("No memories found"):
                    result = _fact_del(app.cfg, qs)
            self._send(200, {"ok": True, "result": result})

        def api_memory_list(self, q):
            from ..tools.memory import _get_db
            with _get_db(app.cfg) as conn:
                mems = conn.execute(
                    "SELECT id, timestamp, content FROM memories ORDER BY id DESC LIMIT 200"
                ).fetchall()
                facts = conn.execute(
                    "SELECT key, value FROM facts ORDER BY key ASC"
                ).fetchall()
            self._send(200, {
                "memories": [{"id": r["id"], "timestamp": r["timestamp"], "content": r["content"]} for r in mems],
                "facts": [{"key": r["key"], "value": r["value"]} for r in facts],
            })
        api_memory_list.method = "GET"

        def api_memory_clear(self, q):
            b = self._json_body()
            if not b.get("confirm"):
                raise ValueError("confirmation required to clear all memory")
            memory_clear_all(app.cfg)
            self._send(200, {"ok": True, "message": "All memories and facts have been wiped."})

        # ---- skills
        def api_skills(self, q):
            from ..tools import skills as _sk
            self._send(200, {"skills": _sk._list_files(app.cfg)})
        api_skills.method = "GET"

        def api_skills_read(self, q):
            from ..tools import skills as _sk
            name = q.get("name", "")
            try:
                p = _sk._path_for(app.cfg, name)
            except ValueError as e:
                return self._err(400, str(e))
            if not p.exists():
                return self._err(404, f"no skill named '{name}'")
            text = p.read_text(encoding="utf-8")
            meta, title, body = _sk.parse(text)
            self._send(200, {"name": name, "title": title, "body": body,
                             "description": meta.get("description", ""),
                             "source": meta.get("source", "user"),
                             "uses": meta.get("uses", "0"), "version": meta.get("version", "1")})
        api_skills_read.method = "GET"

        def api_skills_save(self, q):
            from ..tools import skills as _sk
            b = self._json_body()
            name = (b.get("name") or "").strip()
            body = (b.get("body") or "").strip()
            title = (b.get("title") or "").strip()
            if not name:
                raise ValueError("name is required")
            if not body:
                raise ValueError("body is required")
            try:
                p = _sk._path_for(app.cfg, name)
            except ValueError as e:
                return self._err(400, str(e))
            created, version = _sk.save_skill(
                app.cfg, name, body, title=title or None,
                description=(b.get("description") or "").strip() or None, source="user")
            self._send(200, {"ok": True, "name": name, "created": created, "version": version})

        def api_skills_delete(self, q):
            from ..tools import skills as _sk
            b = self._json_body()
            name = (b.get("name") or "").strip()
            try:
                p = _sk._path_for(app.cfg, name)
            except ValueError as e:
                return self._err(400, str(e))
            if not p.exists():
                return self._err(404, f"no skill named '{name}'")
            p.unlink()
            self._send(200, {"ok": True, "name": name})

        def api_message_delete(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            if s.busy:
                return self._err(409, "this chat is still working")
            idx = b.get("index")
            if idx is None or not (0 <= idx < len(s.history)):
                return self._err(400, "invalid index")
            if idx == 0:
                return self._err(400, "cannot delete the system prompt")
            role = s.history[idx].get("role")
            if role not in ("user", "assistant"):
                return self._err(400, "can only delete user/assistant messages")
            drop_to = idx + 1
            if role == "assistant" and s.history[idx].get("tool_calls"):
                while drop_to < len(s.history) and s.history[drop_to].get("role") == "tool":
                    drop_to += 1
            s.history = s.history[:idx] + s.history[drop_to:]
            s.save()
            self._send(200, {"ok": True})

        def api_upload(self, q):
            name = Path(q.get("name", "upload.bin")).name or "upload.bin"
            data = self._body(MAX_UPLOAD)
            dest = app.cfg.workspace / name
            i = 1
            while dest.exists():
                dest = app.cfg.workspace / f"{Path(name).stem} ({i}){Path(name).suffix}"
                i += 1
            dest.write_bytes(data)
            self._send(200, {"path": dest.name, "size": len(data)})

        # ---- shell jobs
        def api_shell_jobs(self, q):
            from ..tools import shell as _sh
            self._send(200, {"jobs": _sh.list_detached(), "bg_default": _sh.default_background()})
        api_shell_jobs.method = "GET"

        def api_shell_jobs_kill(self, q):
            b = self._json_body()
            from ..tools import shell as _sh
            self._send(200, {"ok": True, "result": _sh.kill_detached(b.get("job_id", ""))})

        def api_shell_jobs_kill_all(self, q):
            from ..tools import shell as _sh
            stopped = 0
            for rec in _sh.list_detached():
                if rec.get("alive"):
                    _sh.kill_detached(rec["id"])
                    stopped += 1
            self._send(200, {"ok": True, "stopped": stopped})

        def api_shell_jobs_log(self, q):
            from ..tools import shell as _sh
            job_id = q.get("job_id", "")
            if not job_id:
                return self._err(400, "job_id is required")
            rec = None
            with _sh._ACTIVE_LOCK:
                rec = _sh._DETACHED.get(job_id)
                if not rec:
                    for jid, r in _sh._DETACHED.items():
                        if jid.startswith(job_id):
                            rec, job_id = r, jid
                            break
            if not rec:
                return self._err(404, "no such background job")
            log_path = rec.get("log_path")
            if not log_path or not Path(log_path).is_file():
                return self._err(404, "this job has no log file")
            try:
                data = Path(log_path).read_bytes()
            except OSError as e:
                return self._err(500, f"could not read log: {e}")
            self._send(200, data, "text/plain; charset=utf-8")
        api_shell_jobs_log.method = "GET"

        # ---- insights: what Omni has learned
        def api_insights(self, q):
            from .. import learnlog, usage as _u
            from ..tools import skills as _sk, memory as _mem
            cfg = app.cfg
            try:
                skills = sorted(_sk._list_files(cfg), key=lambda r: (-r["uses"], r["name"]))
            except Exception:
                skills = []
            facts = notes = 0
            try:
                with _mem._get_db(cfg) as conn:
                    facts = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
                    notes = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            except Exception:
                pass
            snap = _u.snapshot(0)
            self._send(200, {
                "reflect": bool(getattr(cfg, "reflect", True)),
                "skills": [{k: r[k] for k in ("name", "description", "source", "uses", "version", "updated")} for r in skills[:60]],
                "skills_total": len(skills),
                "skills_auto": sum(1 for r in skills if r["source"] == "auto"),
                "facts": facts, "notes": notes,
                "events": learnlog.recent(cfg, 30),
                "usage": {"totals": snap["totals"], "days": snap["days"]},
            })
        api_insights.method = "GET"

        def api_insights_reflect(self, q):
            on = bool(self._json_body().get("on"))
            app.cfg.reflect = on
            self._send(200, {"ok": True, "reflect": on})

        # ---- gateway (OmniRoute-style proxy) + usage
        def _gw(self):
            from .. import gateway as _g
            gw = app.gateway or _g.get(app.cfg)
            return gw

        def api_gateway(self, q):
            gw = self._gw()
            st = gw.status()
            st["pools"] = [{"pool": p["pool"], "model": p["model"], "keys": len(p["keys"]),
                            "ready": p["counts"]["ready"]} for p in app.cfg.providers.summary()]
            self._send(200, st)
        api_gateway.method = "GET"

        def api_gateway_combo(self, q):
            b = self._json_body()
            self._gw().store.set_combo(b.get("name"), b.get("targets") or [], b.get("strategy") or "priority")
            self._send(200, {"ok": True})

        def api_gateway_combo_delete(self, q):
            self._gw().store.delete_combo((self._json_body().get("name") or "").strip())
            self._send(200, {"ok": True})

        def api_gateway_alias(self, q):
            b = self._json_body()
            self._gw().store.set_alias(b.get("pattern"), b.get("target") or "")
            self._send(200, {"ok": True})

        def api_gateway_key_create(self, q):
            b = self._json_body()
            key, kid = self._gw().store.create_key(b.get("name") or "key")
            self._send(200, {"ok": True, "key": key, "id": kid,
                             "note": "copy it now - it is not shown again"})

        def api_gateway_key_delete(self, q):
            self._gw().store.delete_key((self._json_body().get("id") or "").strip())
            self._send(200, {"ok": True})

        def api_gateway_require(self, q):
            gw = self._gw()
            gw.store.data["require_key"] = bool(self._json_body().get("on"))
            gw.store.save()
            self._send(200, {"ok": True, "require_key": gw.store.data["require_key"]})

        def api_usage(self, q):
            from .. import usage as _u
            self._send(200, _u.snapshot(int(q.get("recent", 60) or 60)))
        api_usage.method = "GET"

        def api_usage_reset(self, q):
            from .. import usage as _u
            _u.reset()
            self._send(200, {"ok": True})

        # ---- keys / models
        def api_pool_model(self, q):
            b = self._json_body()
            pm = app.cfg.providers
            pool = pm.set_model(b["pool"], b["model"])
            self._send(200, {"ok": True, "listed": llm.model_listed(app.cfg, pool, b["model"])})

        def api_pool_auto(self, q):
            """Probe candidates and pick a working main+fallback for the pool.

            Returns {pool, main, fallback, saved}. Mirrors /automodel in the
            terminal. Both models are guaranteed to answer a tiny real call
            (or None is returned in the corresponding field).
            """
            b = self._json_body()
            pool = (b.get("pool") or "").strip()
            pm = app.cfg.providers
            if not pool:
                names = pm.pool_names()
                if not names:
                    return self._err(400, "no pools configured")
                pool = names[0]
            pool = pm.resolve_pool(pool)
            try:
                main, fb = pm.pick_auto_models(pool, cfg=app.cfg)
            except Exception as e:
                return self._err(500, f"probe failed: {e}")
            if not main:
                return self._send(200, {"pool": pool, "main": None, "fallback": None,
                                        "saved": False,
                                        "note": "no model answered; check keys/models"})
            pm.set_model(pool, main)
            if fb:
                pm.set_fallbacks(pool, [fb])
            else:
                pm.set_fallbacks(pool, [])
            self._send(200, {"pool": pool, "main": main, "fallback": fb, "saved": True})

        def api_pool_fallbacks(self, q):
            b = self._json_body()
            models = b.get("models", [])
            if isinstance(models, str):
                models = re.split(r"[,\s]+", models)
            kept, dropped = app.cfg.providers.set_fallbacks(b["pool"], models)
            self._send(200, {"ok": True, "kept": kept, "dropped": dropped})

        def api_pool_order(self, q):
            app.cfg.providers.order_pools(self._json_body()["names"])
            self._send(200, {"ok": True})

        def api_pool_remove(self, q):
            app.cfg.providers.remove_pool(self._json_body()["pool"])
            self._send(200, {"ok": True})

        def api_strategy(self, q):
            app.cfg.providers.set_strategy(self._json_body()["strategy"])
            self._send(200, {"ok": True})

        def api_modelmode(self, q):
            b = self._json_body()
            mode = (b.get("mode") or "").strip().lower()
            app.cfg.providers.set_model_mode(mode)
            app.cfg.model_mode = app.cfg.providers.model_mode
            self._send(200, {"ok": True, "model_mode": app.cfg.providers.model_mode})

        def api_keys_add(self, q):
            b = self._json_body()
            keys = [k.strip("'\" ") for k in re.split(r"[\s,;]+", b.get("keys", ""))
                    if k.strip("'\" ") and not k.strip().startswith("#")]
            if not keys:
                raise ValueError("paste at least one key")
            pool = (b.get("pool") or "").strip()
            if not pool:
                from ..providers import detect_provider
                pool = detect_provider(keys[0]) or ""
            if pool and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.\-]*", pool):
                raise ValueError("pool name: letters/digits only")
            added, dup = app.cfg.providers.add_keys(pool, keys,
                                                    (b.get("base_url") or None),
                                                    (b.get("model") or None))
            self._send(200, {"added": len(added), "duplicates": dup})

        def api_keys_remove(self, q):
            app.cfg.providers.remove(self._json_body()["name"])
            self._send(200, {"ok": True})

        def api_keys_revive(self, q):
            b = self._json_body()
            app.cfg.providers.health.clear(name=b.get("name"), pool=b.get("pool"))
            self._send(200, {"ok": True})

        def api_keys_test(self, q):
            b = self._json_body()
            pm = app.cfg.providers
            if b.get("name"):
                names = [b["name"]]
            elif b.get("pool"):
                names = [p.name for p in pm.providers_in(b["pool"])]
            else:
                raise ValueError("name or pool required")
            self._send(200, {"results": app.probe(names)})

        def api_key_models(self, q):
            name = q.get("name", "")
            pm = app.cfg.providers
            p = pm.get(name)
            fresh = (time.time() - (p.models_fetched or 0)) < 600
            if q.get("refresh") == "1" or not p.models or not fresh:
                try:
                    pm.refresh_models(name, force=True)
                except Exception as e:
                    return self._send(200, {"models": p.models or [], "current": p.model,
                                            "error": str(e), "fetched": p.models_fetched})
            self._send(200, {"models": p.models or [], "current": p.model,
                             "fetched": p.models_fetched})
        api_key_models.method = "GET"

        def api_refresh_all(self, q):
            out = app.cfg.providers.refresh_all_models()
            summary = {k: (len(v) if isinstance(v, list) else str(v)) for k, v in out.items()}
            by_pool = {}
            for pool in app.cfg.providers.pool_names():
                try:
                    by_pool[pool] = llm.list_models(app.cfg, pool)
                except Exception:
                    by_pool[pool] = []
            self._send(200, {"refreshed": summary, "models": by_pool})

        def api_key_model(self, q):
            b = self._json_body()
            app.cfg.providers.set_model_for_key(b["name"], b["model"])
            self._send(200, {"ok": True})

        def api_detect(self, q):
            from ..providers import detect_provider
            key = self._json_body().get("key", "")
            self._send(200, {"provider": detect_provider(key)})

        # ---- voice typing
        def api_voice_status(self, q):
            self._send(200, transcribe.status(app.cfg))
        api_voice_status.method = "GET"

        def api_transcribe(self, q):
            data = self._body(transcribe.MAX_AUDIO + 1024)
            words = {p.stem for p in Path(app.cfg.workspace).glob("*") if p.is_dir()} if q.get("hints") == "1" else set()
            self._send(200, transcribe.transcribe(app.cfg, data, media.safe_name(q.get("name", "speech.wav")),
                                                  q.get("lang", ""), ", ".join(sorted(words)[:20])))

        # ---- attachments, media, previews
        def api_attach(self, q):
            sid = q.get("session", "")
            app.session(sid)
            data = self._body(MAX_UPLOAD)
            if not data:
                raise ValueError("that file is empty")
            d = app.cfg.data_dir / "uploads" / sid
            d.mkdir(parents=True, exist_ok=True)
            name = media.safe_name(q.get("name", "file"))
            dest, i = d / name, 1
            while dest.exists():
                if dest.read_bytes() == data:
                    break
                dest = d / f"{Path(name).stem} ({i}){Path(name).suffix}"
                i += 1
            dest.write_bytes(data)
            kind = media.kind_of(dest)
            self._send(200, {"name": name, "path": str(dest), "kind": kind, "size": len(data),
                             "url": app.sign(dest)})

        def api_media(self, q):
            path = q.get("p", "")
            if not hmac.compare_digest(app.sign(path), f"/api/media?p={quote(path)}&s={q.get('s', '')}"):
                return self._err(403, "bad link")
            p = Path(path)
            if not p.is_file():
                return self._err(404, "that file is gone")
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            show = ctype.startswith(("image/", "audio/", "video/")) and "svg" not in ctype or ctype == "application/pdf"
            self._send(200, p.read_bytes(), ctype, [("Content-Disposition", f"{'inline' if show else 'attachment'}; "
                                                     f"filename*=UTF-8''{quote(p.name)}")])
        api_media.method = "GET"

        def api_preview(self, q):
            b = self._json_body()
            if b.get("path"):
                p = Path(b["path"])
                p = (p if p.is_absolute() else app.cfg.workspace / p).resolve()
                roots = [app.cfg.workspace.resolve(), (app.cfg.data_dir / "uploads").resolve()]
                if not p.is_file() or not any(r in p.parents for r in roots):
                    return self._err(404, "only files in the workspace can be previewed")
                return self._send(200, {"url": app.preview(path=p), "name": p.name, "path": str(p)})
            content = str(b.get("content") or "")
            if not content.strip():
                raise ValueError("nothing to preview")
            self._send(200, {"url": app.preview(content=content, kind=b.get("kind") or "html")})

        # ---- what changed, and undo
        def api_changes(self, q):
            s = app.session(q.get("session", ""))
            self._send(200, {"files": checkpoints.changes(app.cfg, s.id, q.get("turn", ""))})
        api_changes.method = "GET"

        def api_changes_revert(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            if s.busy:
                return self._err(409, "wait until Omni has finished")
            res = checkpoints.revert(app.cfg, s.id, str(b.get("turn") or ""), b.get("path") or None, bool(b.get("force")))
            if res["reverted"] and s.history:
                s.history.append({"role": "user", "_internal": True, "content":
                                  "[note] The user undid your changes to: " + ", ".join(res["reverted"])})
                s.save()
            self._send(200, res)

        def api_answer(self, q):
            b = self._json_body()
            rec = app.session(b.get("session", "")).approvals.get(b.get("id"))
            if rec and rec.get("question"):
                rec["answer"] = str(b.get("answer") or "")[:4000]
                rec["event"].set()
            self._send(200, {"ok": bool(rec)})

        def api_mode(self, q):
            b = self._json_body()
            s = app.session(b.get("session", ""))
            if b.get("mode") in ("ask", "plan", "auto"):
                s.mode = b["mode"]
                s.auto = s.mode == "auto"
            if b.get("effort") in loop.EFFORTS:
                s.effort = app.cfg.effort = b["effort"]
            self._send(200, {"mode": "auto" if s.auto else s.mode, "effort": s.effort or app.cfg.effort})

        def api_model_pick(self, q):
            b = self._json_body()
            pm = app.cfg.providers
            pool = pm.resolve_pool(b.get("pool", ""))
            if b.get("model"):
                pm.set_model(pool, b["model"])
            if pm.pool_names()[0] != pool:
                pm.use(pool)
            self._send(200, {"pool": pool, "model": pm.model_of(pool), "vision": llm.sees(pool, pm.model_of(pool))})

        # ---- slash commands
        def api_commands(self, q):
            from .. import usercommands
            from ..tools import skills as _sk
            rows = [{"name": n, "hint": d, "kind": "command"} for n, d, _ in usercommands.listing(app.cfg)]
            rows += [{"name": s["name"], "hint": s.get("description") or s.get("title") or "", "kind": "skill"}
                     for s in _sk._list_files(app.cfg)]
            self._send(200, {"commands": rows})
        api_commands.method = "GET"

        def api_command(self, q):
            line = str(self._json_body().get("line") or "").strip()
            word = line.lstrip("/").split(" ")[0]
            if word == "key" and len(line.split()) < 3:
                return self._err(400, "usage: /key NAME NEW_KEY")
            if word in ("reset", "exit", "auto"):
                return self._err(400, f"/{word} is only for the terminal")
            self._send(200, {"text": commands.handle(app.cfg, line)})

        def api_browse(self, q):
            path = q.get("path") or str(app.cfg.workspace)
            search = q.get("search", "").strip()
            p = Path(path).expanduser()
            try:
                p = p.resolve()
            except OSError:
                p = Path.home()
            if p.is_file():
                p = p.parent
            if not p.is_dir():
                p = Path.home()
            entries = []
            timed_out = False
            try:
                if search:
                    pat = f"*{search}*"
                    count = 0
                    start = time.time()
                    for root, dirs, files in os.walk(p):
                        if time.time() - start > DEEP_SEARCH_TIMEOUT:
                            timed_out = True
                            break
                        dirs[:] = [d for d in dirs
                                   if d not in ("node_modules", "__pycache__", ".git", ".venv",
                                                ".next", "dist", "build", "target", "Pods",
                                                "DerivedData", "AppData", "Library", ".cache")]
                        if q.get("hidden") != "1":
                            dirs[:] = [d for d in dirs if not d.startswith(".")]
                        for name in files:
                            if name.startswith(".") and q.get("hidden") != "1":
                                continue
                            if not fnmatch.fnmatch(name, pat):
                                continue
                            full = Path(root) / name
                            try:
                                st = full.stat()
                            except OSError:
                                continue
                            entries.append({"name": str(full.relative_to(p)),
                                            "path": str(full),
                                            "dir": False, "size": st.st_size,
                                            "mtime": int(st.st_mtime)})
                            count += 1
                            if count >= 200:
                                break
                        if count >= 200 or timed_out:
                            break
                else:
                    for c in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                        if c.name.startswith(".") and q.get("hidden") != "1":
                            continue
                        try:
                            st = c.stat()
                            entries.append({"name": c.name, "path": str(c),
                                            "dir": c.is_dir(), "size": st.st_size,
                                            "mtime": int(st.st_mtime)})
                        except OSError:
                            continue
            except PermissionError:
                return self._err(403, "permission denied")
            drives = []
            if os.name == "nt":
                for d in string.ascii_uppercase:
                    if Path(f"{d}:\\").exists():
                        drives.append(f"{d}:\\")
            else:
                drives = ["/", str(Path.home())]
            self._send(200, {
                "path": str(p),
                "parent": str(p.parent) if p.parent != p else None,
                "entries": entries[:2000],
                "drives": drives,
                "timed_out": timed_out,
            })
        api_browse.method = "GET"

        def api_workspace_set(self, q):
            b = self._json_body()
            new_ws = app.set_workspace(b.get("path", ""))
            self._send(200, {"workspace": str(new_ws)})

        def api_workspace_mkdir(self, q):
            b = self._json_body()
            parent = Path(b.get("parent") or str(app.cfg.workspace)).expanduser().resolve()
            name = (b.get("name") or "").strip()
            if not name:
                raise ValueError("name is required")
            if "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError("invalid folder name")
            if not parent.is_dir():
                raise ValueError(f"parent is not a directory: {parent}")
            target = parent / name
            try:
                target.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                raise ValueError(f"already exists: {target}")
            self._send(200, {"path": str(target)})

        def api_workspace_pick(self, q):
            import queue as _queue
            import threading as _threading

            result_q: "_queue.Queue" = _queue.Queue()

            def _worker():
                try:
                    try:
                        import tkinter as tk
                        from tkinter import filedialog
                    except Exception as e:
                        result_q.put(("error", f"tkinter not available: {e}"))
                        return
                    try:
                        root = tk.Tk()
                    except Exception as e:
                        result_q.put(("error", f"no display available on the server: {e}"))
                        return
                    # Withdraw the empty root so only the dialog is visible.
                    try:
                        root.withdraw()
                        root.update_idletasks()
                    except Exception:
                        pass

                    # --- bring the dialog to the FRONT, without the taskbar
                    # blink the old `-topmost`-for-the-whole-lifetime caused.
                    #
                    # Windows' foreground-lock rules will refuse to front a
                    # window belonging to a background process unless one of
                    # these is true:
                    #   * it's -topmost  (causes the blink; we do it briefly)
                    #   * SetForegroundWindow(hwnd) is called from the thread
                    #     that owns the window
                    #   * it has an owner that is the active window
                    #
                    # The reliable recipe:
                    #   1. flip -topmost ON right before showing
                    #   2. after the dialog is mapped, call SetForegroundWindow
                    #   3. flip -topmost OFF ~250 ms later
                    #
                    # This satisfies Windows' rules for a fraction of a
                    # second, the dialog gets real foreground focus, then it
                    # behaves like any normal window (no blink, no pinning).
                    try:
                        root.attributes("-topmost", True)
                    except Exception:
                        pass

                    def _front(hwnd_root):
                        try:
                            import ctypes
                            from ctypes import wintypes
                            user32 = ctypes.WinDLL("user32", use_last_error=True)
                            hwnd = wintypes.HWND(hwnd_root)
                            # ShowWindow(SW_RESTORE=9) then
                            # SetForegroundWindow so it doesn't open minimized
                            # or behind the browser.
                            user32.ShowWindow(hwnd, 9)
                            # WS_EX_TOOLWINDOW (0x80) keeps the dialog out of
                            # the taskbar and out of Alt-Tab. Use the extended
                            # style via GetWindowLongPtrW/SetWindowLongPtrW.
                            GWL_EXSTYLE = -20
                            WS_EX_TOOLWINDOW = 0x00000080
                            get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
                            set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
                            try:
                                ex = get_long(hwnd, GWL_EXSTYLE)
                                set_long(hwnd, GWL_EXSTYLE, ex | WS_EX_TOOLWINDOW)
                            except Exception:
                                pass
                            user32.SetForegroundWindow(hwnd)
                        except Exception:
                            pass

                    def _unpin():
                        try:
                            root.attributes("-topmost", False)
                        except Exception:
                            pass

                    try:
                        # Schedule the foreground grab + unpin on the Tk loop,
                        # so we don't block the filedialog call below.
                        root.after(120, lambda: _front(root.winfo_id()))
                        root.after(380, _unpin)
                        chosen = filedialog.askdirectory(
                            parent=root,
                            initialdir=str(app.cfg.workspace),
                            title="Choose the Omni workspace folder",
                            mustexist=True,
                        )
                    finally:
                        # On macOS/Linux, tkinter's focus_force is enough to
                        # front the dialog. On Windows we already fronted it
                        # via SetForegroundWindow above.
                        try:
                            root.destroy()
                        except Exception:
                            pass
                    result_q.put(("ok", chosen or ""))
                except Exception as e:
                    result_q.put(("error", f"{type(e).__name__}: {e}"))

            t = _threading.Thread(target=_worker, daemon=True,
                                  name="omni-folder-picker")
            t.start()
            try:
                status, value = result_q.get(timeout=300)
            except _queue.Empty:
                return self._err(504, "the folder picker timed out")
            if status == "error":
                return self._err(501, value)
            if not value:
                return self._send(200, {"cancelled": True})
            try:
                new_ws = app.set_workspace(value)
            except ValueError as e:
                return self._err(400, str(e))
            self._send(200, {"workspace": str(new_ws)})

        # ---- MCP: CRUD
        def api_mcp(self, q):
            self._send(200, {"servers": app.mcp_state()})
        api_mcp.method = "GET"

        def api_mcp_add(self, q):
            b = self._json_body()
            self._send(200, app.mcp_add(b))

        def api_mcp_update(self, q):
            b = self._json_body()
            old = b.get("old_name") or b.get("name") or ""
            self._send(200, app.mcp_update(old, b))

        def api_mcp_delete(self, q):
            b = self._json_body()
            app.mcp_delete(b.get("name", ""))
            self._send(200, {"ok": True})

        def api_mcp_start(self, q):
            b = self._json_body()
            self._send(200, app.mcp_start(b.get("name", "")))

        def api_mcp_stop(self, q):
            b = self._json_body()
            app.mcp_stop(b.get("name", ""))
            self._send(200, {"ok": True})

        def api_mcp_restart(self, q):
            b = self._json_body()
            name = b.get("name", "")
            app.mcp_stop(name)
            self._send(200, app.mcp_start(name))

        def api_mcp_registry(self, q):
            from .. import mcp_registry
            cache = app.cfg.data_dir / "mcp_registry.json"
            if q.get("refresh") == "1":
                try:
                    if cache.exists():
                        cache.unlink()
                except OSError:
                    pass
            installed = set()
            if getattr(app.cfg, "mcp", None):
                installed = set(app.cfg.mcp.servers.keys())
            try:
                limit = min(max(1, int(q.get("limit", 200))), 500)
            except ValueError:
                limit = 200
            try:
                rows = mcp_registry.search(cache, q.get("q", ""),
                                           limit=limit, installed=installed)
                self._send(200, {"servers": rows, "cached": cache.exists()})
            except Exception as e:
                self._send(200, {"servers": [], "error": str(e)})
        api_mcp_registry.method = "GET"

        # ---- logs (backend diagnostics, opt-in)
        def api_logs_tail(self, q):
            try:
                n = min(max(1, int(q.get("n", 200))), 2000)
            except ValueError:
                n = 200
            self._send(200, {"lines": logs.recent(n)})
        api_logs_tail.method = "GET"

        # ---- learning (read-only stats for the UI)
        def api_learning(self, q):
            self._send(200, {
                "shapes": dict(learning._SHAPE_STATS),
                "tools": dict(learning._TOOL_STATS),
                "models": dict(learning._MODEL_STATS),
                "corrections": list(learning._CORRECTIONS)[-20:],
            })
        api_learning.method = "GET"

        # ---- schedules
        def api_schedules(self, q):
            self._send(200, {"jobs": scheduler.list_jobs()})
        api_schedules.method = "GET"

        def api_schedules_add(self, q):
            b = self._json_body()
            job = scheduler.add(b.get("name", "job"), b.get("prompt", ""),
                                int(b.get("every") or 0) if not b.get("cron") else 0,
                                int(b.get("first_delay", 0) or 0), b.get("cron") or "")
            self._send(200, job)

        def api_schedules_cancel(self, q):
            b = self._json_body()
            self._send(200, {"ok": True, "result": scheduler.remove(b.get("id", ""))})

        # ---- parallel (manual fan-out from the UI, same engine as the tool)
        def api_parallel(self, q):
            b = self._json_body()
            tasks = b.get("tasks") or []
            if not isinstance(tasks, list) or not tasks:
                return self._err(400, "tasks must be a non-empty list")
            from ..concurrency import Task, run_graph
            from ..tools.registry import call as _call
            parsed = [Task(id=str(t.get("id") or f"t{i+1}"),
                           tool=str(t.get("tool") or ""),
                           args=t.get("args") or {},
                           needs=[str(x) for x in (t.get("needs") or [])],
                           retries=int(t.get("retries") or 1))
                      for i, t in enumerate(tasks) if isinstance(t, dict)]
            results = run_graph(app.cfg, _call, parsed,
                                cancel=None, max_workers=int(b.get("max_workers") or 4))
            self._send(200, {"results": [
                {"id": r.id, "ok": r.ok, "output": r.output, "ms": r.ms,
                 "attempts": r.attempts} for r in results]})

    return H


def serve(cfg, host="127.0.0.1", port=8765, open_browser=True, on_url=None):
    if port == 8765:
        try:
            path_hash = int(hashlib.md5(str(cfg.data_dir).encode()).hexdigest(), 16)
            port = 8000 + (path_hash % 1000)
        except Exception:
            pass

    token = os.environ.get("AGENT_UI_TOKEN") or secrets.token_urlsafe(18)
    loopback = host in ("127.0.0.1", "localhost", "::1")
    hosts = {"127.0.0.1", "localhost", "::1"} if loopback else None
    app = App(cfg, token, hosts)
    try:
        from .. import gateway as _gateway
        app.gateway = _gateway.start_background(cfg)
    except Exception as e:
        logs.warn(f"gateway not started: {e}")
    srv = None

    for p in range(port, port + 100):
        try:
            srv = ThreadingHTTPServer((host, p), make_handler(app))
            port = p
            break
        except OSError:
            continue

    if srv is None:
        raise SystemExit(f"No free port found in range {port} to {port + 100}")
    srv.daemon_threads = True
    url = f"http://{'localhost' if loopback else host}:{port}/?token={token}"
    print(f"Omni UI running.  Open:  {url}\n(keep this link private - it unlocks the agent; Ctrl+C to stop)")
    if not loopback:
        print("WARNING: listening beyond this computer. Anyone with the link can run commands as you.")
    if app.gateway:
        print(f"Omni Gateway (OpenAI + Anthropic compatible) on {app.gateway.url}  "
              f"- point Cursor / Claude Code / any SDK at it")
    if cfg.providers.load_error:
        print("WARNING:", cfg.providers.load_error)
    if getattr(cfg, "mcp", None) and cfg.mcp.servers:
        names = ", ".join(f"{n}({len(s.tools)})" for n, s in cfg.mcp.servers.items())
        print(f"MCP servers: {names}")
    if on_url is not None:
        try:
            on_url(url)
        except Exception:
            pass
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        srv.server_close()
        try:
            if app.gateway:
                app.gateway.stop()
            from .. import usage as _usage
            _usage.flush()
        except Exception:
            pass
        try:
            from ..tools import browser as _browser
            _browser.shutdown()
        except Exception:
            pass
        try:
            cfg.providers.health.flush()
        except Exception:
            pass
        if getattr(cfg, "mcp", None):
            cfg.mcp.stop_all()