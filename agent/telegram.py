# agent/telegram.py
"""Talk to Omni from Telegram (long polling, stdlib only).

    TELEGRAM_BOT_TOKEN=123:abc  TELEGRAM_ALLOWED_USERS=11111111,@yourname  omni telegram

Safety: an allow-list is REQUIRED — the bot runs tools on this computer, so it
refuses to start without one. Anything that needs approval (shell, writes ...)
is asked in the chat: reply /yes or /no (120 s, then it is denied) unless
AGENT_AUTO_APPROVE=1.

Commands: /new (fresh chat) · /stop (cancel the running task) · /undo · /yes /no · /help
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request

from . import logs, loop, safety

API = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
CHUNK = 3900
APPROVAL_TIMEOUT = 120


def split_message(text: str, limit: int = CHUNK) -> list[str]:
    text = (text or "").strip() or "(empty reply)"
    out = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    out.append(text)
    return out


class Chat:
    def __init__(self):
        self.history = None
        self.marks: list[int] = []
        self.busy = threading.Lock()
        self.cancel = threading.Event()
        self.pending: dict | None = None      # {"event": Event, "ok": bool}


class Bot:
    def __init__(self, cfg, token: str, allowed: set[str]):
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is not set")
        if not allowed:
            raise ValueError("TELEGRAM_ALLOWED_USERS is required (comma-separated numeric ids or @usernames). "
                             "Without an allow-list anyone who finds the bot could run commands on your computer.")
        self.cfg, self.token = cfg, token
        self.allowed = {a.strip().lstrip("@").lower() for a in allowed if a.strip()}
        self.chats: dict[int, Chat] = {}
        self.stop = threading.Event()
        self.me = ""

    # ---- telegram api
    def call(self, method, timeout=40, **params):
        req = urllib.request.Request(f"{API}/bot{self.token}/{method}",
                                     data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"telegram {method}: HTTP {e.code} {e.read()[:200]!r}")
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method}: {data.get('description')}")
        return data.get("result")

    def send(self, chat_id, text):
        for part in split_message(text):
            try:
                self.call("sendMessage", chat_id=chat_id, text=part, disable_web_page_preview=True)
            except Exception as e:
                logs.warn(f"telegram: send failed: {e}")
                return

    def typing(self, chat_id):
        try:
            self.call("sendChatAction", timeout=10, chat_id=chat_id, action="typing")
        except Exception:
            pass

    # ---- access control
    def is_allowed(self, user: dict) -> bool:
        return str(user.get("id")) in self.allowed or (user.get("username") or "").lower() in self.allowed

    # ---- dispatch
    def handle(self, update: dict):
        msg = update.get("message") or update.get("edited_message")
        media_ = msg and (msg.get("photo") or msg.get("document") or msg.get("voice") or msg.get("audio"))
        if not msg or not (msg.get("text") or media_):
            return
        chat_id = msg["chat"]["id"]
        user = msg.get("from") or {}
        if not self.is_allowed(user):
            self.send(chat_id, f"Not authorised. (your Telegram id: {user.get('id')})")
            logs.warn(f"telegram: rejected user {user.get('id')} @{user.get('username')}")
            return
        text = (msg.get("text") or msg.get("caption") or "").strip()
        chat = self.chats.setdefault(chat_id, Chat())
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        if cmd in ("/yes", "/no", "/approve", "/deny"):
            p = chat.pending
            if p:
                p["ok"] = cmd in ("/yes", "/approve")
                p["event"].set()
            else:
                self.send(chat_id, "Nothing is waiting for approval.")
            return
        if cmd == "/stop":
            chat.cancel.set()
            if chat.pending:
                chat.pending["event"].set()
            self.send(chat_id, "Stopping…")
            return
        if cmd in ("/start", "/help"):
            self.send(chat_id, "Send me a task and I'll do it on the computer I run on.\n"
                               "/new fresh chat · /stop cancel · /undo drop last exchange · /yes /no answer approval requests")
            return
        if cmd == "/new":
            chat.history, chat.marks = None, []
            self.send(chat_id, "Started a fresh chat.")
            return
        if cmd == "/undo":
            if chat.history is not None and chat.marks and not chat.busy.locked():
                del chat.history[chat.marks.pop():]
                self.send(chat_id, "Removed the last exchange (file changes are not reverted).")
            else:
                self.send(chat_id, "Nothing to undo.")
            return
        if cmd:
            self.send(chat_id, "Unknown command. /help")
            return
        if chat.busy.locked():
            self.send(chat_id, "Still working on the previous message. /stop to cancel it.")
            return
        files = []
        if media_:
            try:
                files, spoken = self._fetch(chat_id, msg)
            except Exception as e:
                self.send(chat_id, f"I could not get that file: {e}")
                return
            if spoken is not None:
                if not spoken:
                    self.send(chat_id, "I could not hear any speech in that.")
                    return
                self.send(chat_id, f"Heard: {spoken}")
                text = (text + "\n" + spoken).strip()
        threading.Thread(target=self._run, args=(chat_id, chat, text, files), daemon=True,
                         name=f"omni-tg-{chat_id}").start()

    def _fetch(self, chat_id, msg):
        """Download an attachment. Returns (files, transcript or None)."""
        from . import media, transcribe
        voice = msg.get("voice") or msg.get("audio")
        f = voice or msg.get("document") or max(msg["photo"], key=lambda p: p.get("file_size") or p.get("width", 0))
        info = self.call("getFile", timeout=20, file_id=f["file_id"])
        with urllib.request.urlopen(f"{API}/file/bot{self.token}/{info['file_path']}", timeout=60) as r:
            data = r.read(25 * 1024 * 1024)
        name = media.safe_name(f.get("file_name") or info["file_path"])
        if voice:
            name = name.rsplit(".", 1)[0] + ".ogg" if name.endswith(".oga") else name
            return [], transcribe.transcribe(self.cfg, data, name)["text"]
        d = self.cfg.data_dir / "uploads" / f"tg{chat_id}"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{int(time.time())}-{name}"
        p.write_bytes(data)
        return [{"path": str(p), "name": name}], None

    def _approver(self, chat_id, chat):
        def ask(action, tool=None):
            if getattr(self.cfg, "auto_approve", False):
                return True
            p = {"event": threading.Event(), "ok": False}
            chat.pending = p
            self.send(chat_id, f"Approve this?\n{str(action)[:1500]}\n\nReply /yes or /no")
            p["event"].wait(APPROVAL_TIMEOUT)
            chat.pending = None
            return bool(p["ok"]) and not chat.cancel.is_set()
        return ask

    def _run(self, chat_id, chat, text, files=()):
        with chat.busy:
            chat.cancel.clear()
            if chat.history is None:
                chat.history = loop.new_history(self.cfg)
            safety.set_approver(self._approver(chat_id, chat))
            chat.marks.append(len(chat.history))
            stop_typing = threading.Event()

            def pulse():
                while not stop_typing.is_set():
                    self.typing(chat_id)
                    stop_typing.wait(4)
            threading.Thread(target=pulse, daemon=True).start()
            try:
                from . import media
                final = loop.run(self.cfg, chat.history, text or "See the attached file.", on_event=lambda *a, **k: None,
                                 message=media.build_message(self.cfg, text, files) if files else None,
                                 cancel=chat.cancel, session_id=hashlib.md5(f"tg{chat_id}".encode()).hexdigest()[:16])
            except Exception as e:
                final = f"[error] {type(e).__name__}: {e}"
            finally:
                stop_typing.set()
            self.send(chat_id, final)

    # ---- main loop
    def run_forever(self):
        try:
            self.me = (self.call("getMe", timeout=15) or {}).get("username", "")
        except Exception as e:
            raise RuntimeError(f"could not reach Telegram: {e}")
        logs.notice(f"telegram: bot @{self.me} online; allowed: {', '.join(sorted(self.allowed))}")
        offset, backoff = 0, 1
        while not self.stop.is_set():
            try:
                updates = self._poll(offset)
                backoff = 1
            except Exception as e:
                logs.warn(f"telegram: poll failed: {e}; retrying in {backoff}s")
                self.stop.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue
            for u in updates or []:
                offset = max(offset, u.get("update_id", 0) + 1)
                try:
                    self.handle(u)
                except Exception as e:
                    logs.warn(f"telegram: handler error: {e}")

    def _poll(self, offset):
        req = urllib.request.Request(f"{API}/bot{self.token}/getUpdates",
                                     data=json.dumps({"offset": offset, "timeout": 25,
                                                      "allowed_updates": ["message", "edited_message"]}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=40) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        if not data.get("ok"):
            raise RuntimeError(data.get("description") or "getUpdates failed")
        return data.get("result") or []


def from_env(cfg) -> Bot:
    allowed = {x for x in os.environ.get("TELEGRAM_ALLOWED_USERS", "").replace(";", ",").split(",") if x.strip()}
    return Bot(cfg, os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), allowed)
