# agent/cdp.py
"""Drive the Chrome/Edge/Brave already installed on this computer.

Speaks the Chrome DevTools Protocol over a small WebSocket client written with
the standard library: no Selenium, no driver download, nothing extra in the exe.
Omni gets its own persistent profile (data/browser-profile), so it never touches
your normal browser profile, and sign-ins you do in its window are kept.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path


class BrowserError(Exception):
    pass


# ------------------------------------------------------------------ websocket
class WS:
    def __init__(self, host, port, path, timeout=10):
        self.s = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            d = self.s.recv(4096)
            if not d:
                raise BrowserError("the browser closed the connection")
            self.buf += d
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise BrowserError("the browser refused the connection")
        self.s.settimeout(None)
        self.lock = threading.Lock()

    def _read(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d:
                raise ConnectionError("closed")
            self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text, op=1):
        data = text.encode() if isinstance(text, str) else text
        n = len(data)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        big = int.from_bytes(data, "big") ^ int.from_bytes((mask * (n // 4 + 1))[:n], "big") if n else 0
        with self.lock:
            self.s.sendall(head + mask + big.to_bytes(n, "big"))

    def recv(self):
        out = b""
        while True:
            a, b = self._read(2)
            n = b & 127
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            data = self._read(n)
            op = a & 15
            if op == 8:
                raise ConnectionError("closed")
            if op == 9:
                self.send(data, 10)
                continue
            if op == 10:
                continue
            out += data
            if a & 0x80:
                return out.decode("utf-8", "replace")

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


# ------------------------------------------------------------------ finding a browser
def find_browser():
    env = os.environ.get("AGENT_BROWSER_PATH", "").strip()
    if env:
        return env if Path(env).exists() else None
    if os.name == "nt":
        bases = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rel = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
               r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
        for r in rel:
            for b in bases:
                if b and (Path(b) / r).exists():
                    return str(Path(b) / r)
        return None
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
            p = f"/Applications/{app}.app/Contents/MacOS/{app}"
            if Path(p).exists():
                return p
        return None
    for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
        p = shutil.which(n)
        if p:
            return p
    return None


def headless_default():
    v = os.environ.get("AGENT_BROWSER_HEADLESS", "").strip().lower()
    if v:
        return v not in ("0", "false", "no", "off")
    return sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


class Browser:
    """One browser process; tabs are addressed by CDP session id."""

    def __init__(self, profile: Path, downloads: Path, headless=None):
        exe = find_browser()
        if not exe:
            raise BrowserError("No Chrome, Edge, Brave or Chromium found on this computer. Install one, or set "
                               "AGENT_BROWSER_PATH to its program file.")
        profile.mkdir(parents=True, exist_ok=True)
        port_file = profile / "DevToolsActivePort"
        try:
            port_file.unlink()
        except OSError:
            pass
        self.headless = headless_default() if headless is None else headless
        args = [exe, f"--user-data-dir={profile}", "--remote-debugging-port=0", "--no-first-run",
                "--no-default-browser-check", "--disable-features=Translate", "--window-size=1280,860", "about:blank"]
        if self.headless:
            args.insert(1, "--headless=new")
        if (hasattr(os, "geteuid") and os.geteuid() == 0) or Path("/.dockerenv").exists():
            args.insert(1, "--no-sandbox")       # as root and inside containers Chrome cannot sandbox itself
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, **kw)
        deadline = time.time() + 25
        port = path = None
        while time.time() < deadline:
            try:
                a = port_file.read_text().split("\n")
                if len(a) >= 2 and a[1].startswith("/"):
                    port, path = int(a[0]), a[1].strip()
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        if not port:
            self.proc.kill()
            raise BrowserError("the browser did not start in time (is another Omni using the same profile?)")
        self.ws = WS("127.0.0.1", port, path)
        self.n = 0
        self.wait: dict = {}
        self.lock = threading.Lock()
        self.alive = True
        self.dialogs: dict = {}      # session -> last dialog text
        self.opened: list = []       # targets opened by a page
        threading.Thread(target=self._reader, daemon=True, name="omni-cdp").start()
        self.cmd("Target.setDiscoverTargets", {"discover": True})
        try:
            self.cmd("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(downloads)})
        except BrowserError:
            pass

    def _reader(self):
        try:
            while True:
                m = json.loads(self.ws.recv())
                if "id" in m:
                    slot = self.wait.pop(m["id"], None)
                    if slot:
                        slot["r"] = m
                        slot["e"].set()
                    continue
                meth, par, ses = m.get("method"), m.get("params") or {}, m.get("sessionId")
                if meth == "Page.javascriptDialogOpening":
                    ok = par.get("type") in ("alert", "beforeunload")
                    self.dialogs[ses] = f"{par.get('type')}: {par.get('message')} ({'accepted' if ok else 'dismissed'})"
                    self._send("Page.handleJavaScriptDialog", {"accept": ok}, ses)
                elif meth == "Target.targetCreated":
                    t = par.get("targetInfo") or {}
                    if t.get("type") == "page" and t.get("openerId"):
                        self.opened.append(t["targetId"])
        except Exception:
            pass
        self.alive = False
        for s in list(self.wait.values()):
            s["e"].set()

    def _send(self, method, params=None, session=None):
        with self.lock:
            self.n += 1
            i = self.n
            slot = self.wait[i] = {"e": threading.Event(), "r": None}
        msg = {"id": i, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        return i, slot

    def cmd(self, method, params=None, session=None, timeout=30):
        if not self.alive:
            raise BrowserError("the browser was closed")
        i, slot = self._send(method, params, session)
        if not slot["e"].wait(timeout):
            self.wait.pop(i, None)
            raise BrowserError(f"the browser did not answer ({method})")
        r = slot["r"]
        if r is None:
            raise BrowserError("the browser was closed")
        if r.get("error"):
            raise BrowserError(r["error"].get("message") or method)
        return r.get("result") or {}

    def new_tab(self, target=None):
        if target is None:
            target = self.cmd("Target.createTarget", {"url": "about:blank"})["targetId"]
        ses = self.cmd("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        for d in ("Page", "Runtime"):
            self.cmd(d + ".enable", {}, ses)
        if self.headless:
            self.cmd("Emulation.setDeviceMetricsOverride",
                     {"width": 1280, "height": 860, "deviceScaleFactor": 1, "mobile": False}, ses)
        return Tab(self, target, ses)

    def close(self):
        try:
            self.cmd("Browser.close", timeout=3)
        except Exception:
            pass
        self.ws.close()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


_KEYS = {"enter": ("Enter", 13, "\r"), "tab": ("Tab", 9, ""), "escape": ("Escape", 27, ""), "esc": ("Escape", 27, ""),
         "backspace": ("Backspace", 8, ""), "delete": ("Delete", 46, ""), "arrowup": ("ArrowUp", 38, ""),
         "arrowdown": ("ArrowDown", 40, ""), "arrowleft": ("ArrowLeft", 37, ""), "arrowright": ("ArrowRight", 39, ""),
         "pageup": ("PageUp", 33, ""), "pagedown": ("PageDown", 34, ""), "home": ("Home", 36, ""),
         "end": ("End", 35, ""), "space": (" ", 32, " ")}

SNAPSHOT_JS = r"""
(max) => {
  const els = window.__omniEls = [], out = []; let size = 0, buf = "", cut = false;
  const flush = () => { const t = buf.replace(/\s+/g, " ").trim(); buf = ""; if (t) push(t); };
  const push = s => { if (cut) return; size += s.length + 1; if (size > max) { cut = true; return; } out.push(s); };
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.opacity !== "0"; };
  const clip = (s, n) => { s = (s || "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; };
  const role = e => { const t = e.tagName.toLowerCase(), r = e.getAttribute("role");
    if (r && /^(button|link|checkbox|radio|tab|menuitem|option|switch|combobox|textbox|searchbox|slider|treeitem|menuitemcheckbox|menuitemradio)$/.test(r)) return r;
    if (t === "a" && e.href) return "link"; if (t === "button" || t === "summary") return "button";
    if (t === "select") return "select"; if (t === "textarea" || e.isContentEditable && !(e.parentElement && e.parentElement.isContentEditable)) return "textbox";
    if (t === "input") { const y = e.type; return y === "hidden" ? null : /^(submit|button|reset|image)$/.test(y) ? "button" : /^(checkbox|radio|range|file|password)$/.test(y) ? y : "textbox"; }
    if (e.onclick || (e.tabIndex === 0 && getComputedStyle(e).cursor === "pointer")) return "clickable"; return null; };
  const name = e => { const by = e.getAttribute("aria-labelledby");
    const lab = by && by.split(" ").map(i => (document.getElementById(i) || {}).innerText || "").join(" ");
    return clip(e.getAttribute("aria-label") || lab || (e.labels && e.labels[0] && e.labels[0].innerText) || (/^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) ? "" : e.innerText) ||
      e.placeholder || e.title || e.alt || (e.querySelector && (e.querySelector("img[alt]") || {}).alt) || (e.type === "submit" ? e.value : "") || e.name || "", 90); };
  const walk = n => { if (cut) return;
    if (n.nodeType === 3) { buf += n.nodeValue; return; }
    if (n.nodeType !== 1) return; const t = n.tagName;
    if (/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|SVG|svg|HEAD)$/.test(t)) return;
    const st = getComputedStyle(n); if (st.display === "none") return;
    const r = role(n);
    if (r && (seen(n) || r === "file")) { flush(); const id = els.push(n); let s = "[" + id + "] " + r + ' "' + name(n) + '"';
      if (/^(textbox|searchbox|combobox)$/.test(r)) s += ' value="' + clip(n.value !== undefined ? n.value : n.innerText, 80) + '"';
      if (r === "select") s += ' selected="' + clip((n.selectedOptions[0] || {}).text, 40) + '" options=' + JSON.stringify([...n.options].slice(0, 15).map(o => clip(o.text, 30)));
      if (/checkbox|radio|switch/.test(r)) s += (n.checked || n.getAttribute("aria-checked") === "true") ? " (checked)" : " (not checked)";
      if (n.disabled || n.getAttribute("aria-disabled") === "true") s += " (disabled)";
      push(s); if (r !== "clickable" && r !== "textbox") return; if (r === "textbox") return; }
    const block = /^(block|flex|grid|list-item|table|table-row|flow-root)/.test(st.display); if (block) flush();
    if (/^H[1-6]$/.test(t)) { const s = clip(n.innerText, 160); if (s && !n.querySelector("a,button")) { push("#".repeat(+t[1]) + " " + s); return; } }
    if (t === "IMG" && n.alt) buf += " (image: " + clip(n.alt, 80) + ") ";
    if (t === "IFRAME") { try { if (n.contentDocument && n.contentDocument.body) { flush(); walk(n.contentDocument.body); flush(); } } catch (_) {} return; }
    const kids = n.shadowRoot ? n.shadowRoot.childNodes : n.childNodes; for (const c of kids) walk(c);
    if (t === "TD" || t === "TH") buf += " | "; if (block) flush(); };
  if (document.body) walk(document.body); flush();
  const d = document.documentElement, y = Math.round(scrollY), h = innerHeight, H = Math.max(d.scrollHeight, 1);
  return { url: location.href, title: document.title, lines: out, cut, scroll: `${y}-${y + h} of ${H}px`, n: els.length };
}"""


class Tab:
    def __init__(self, br, target, session):
        self.br, self.target, self.session = br, target, session

    def cmd(self, method, params=None, timeout=30):
        return self.br.cmd(method, params, self.session, timeout)

    def js(self, fn, *args, timeout=30):
        """Call a JS function expression with JSON arguments; returns its JSON value."""
        expr = f"({fn})({','.join(json.dumps(a) for a in args)})"
        r = self.cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout)
        if r.get("exceptionDetails"):
            e = r["exceptionDetails"]
            raise BrowserError(((e.get("exception") or {}).get("description") or e.get("text") or "script error").split("\n")[0])
        return (r.get("result") or {}).get("value")

    def settle(self, cancel=None, timeout=12.0):
        """Wait until the page is loaded and has stopped changing."""
        end, last, calm = time.time() + timeout, None, 0
        while time.time() < end:
            if cancel is not None and cancel.is_set():
                return
            try:
                s = self.js("() => document.readyState + '|' + location.href + '|' + "
                            "(document.body ? document.body.innerText.length : 0)", timeout=5)
            except BrowserError:
                s = None                     # navigating
            if s and s.startswith("complete") and s == last:
                calm += 1
                if calm >= 2:
                    return
            else:
                calm = 0
            last = s
            time.sleep(0.2)

    def goto(self, url, cancel=None):
        r = self.cmd("Page.navigate", {"url": url})
        if r.get("errorText"):
            raise BrowserError(f"could not open {url}: {r['errorText']}")
        self.settle(cancel)

    def snapshot(self, max_chars=9000):
        return self.js(SNAPSHOT_JS, max_chars)

    def point(self, ref):
        """Scroll the element into view and return its centre, or None to use el.click()."""
        r = self.js("""(i) => { const e = (window.__omniEls || [])[i - 1];
            if (!e || !e.isConnected) return {err: "gone"};
            e.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
            if (e.ownerDocument !== document) return {x: null};
            const b = e.getBoundingClientRect(), x = b.x + b.width / 2, y = b.y + b.height / 2;
            const top = document.elementFromPoint(x, y);
            return {x: top && (e.contains(top) || top.contains(e) || top.getRootNode() !== document) ? x : null, y,
                    type: e.type || "", tag: e.tagName}; }""", int(ref))
        if r.get("err"):
            raise BrowserError(f"element [{ref}] is no longer on the page. Take a new snapshot and use its numbers.")
        return r

    def click(self, ref, double=False):
        p = self.point(ref)
        if p["x"] is None:
            self.js("(i) => { window.__omniEls[i - 1].click(); }", int(ref))
            return
        for n in range(1, 3 if double else 2):
            for t in ("mousePressed", "mouseReleased"):
                self.cmd("Input.dispatchMouseEvent", {"type": t, "x": p["x"], "y": p["y"], "button": "left", "clickCount": n})

    def key(self, combo):
        parts = [x.strip() for x in combo.replace("++", "+plus").split("+")]
        mods = sum({"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "shift": 8}.get(x.lower(), 0) for x in parts[:-1])
        k = "+" if parts[-1] == "plus" else parts[-1]
        name, code, text = _KEYS.get(k.lower(), (k, ord(k.upper()) if len(k) == 1 else 0, k if len(k) == 1 else ""))
        base = {"key": name, "windowsVirtualKeyCode": code, "modifiers": mods}
        self.cmd("Input.dispatchKeyEvent", dict(base, type="keyDown", **({"text": text} if text and not mods & 7 else {})))
        self.cmd("Input.dispatchKeyEvent", dict(base, type="keyUp"))

    def screenshot(self, full=False):
        par = {"format": "png"}
        if full:
            m = self.cmd("Page.getLayoutMetrics")["cssContentSize"]
            par.update(captureBeyondViewport=True, clip={"x": 0, "y": 0, "width": m["width"],
                                                         "height": min(m["height"], 6000), "scale": 1})
        return base64.b64decode(self.cmd("Page.captureScreenshot", par, timeout=60)["data"])
