# agent/llm.py
"""OpenAI-compatible chat client with automatic key rotation, model fallback,
provider failover, rich progress events and light self-healing.

Order of attempts for one request
---------------------------------
for each pool (service) in priority order:
    for each model in pm.model_chain(pool)   # auto mode ranks the list
        for each usable key (scored, not blind round-robin):
            try -> success: return
                   failure: classify, cooldown the right thing, continue

Never-fail behaviour
--------------------
`chat_ex` does NOT raise on a "all keys failed" cycle. It waits (up to
`max_wait`, then a growing backoff capped at 60s) and tries again. It
only raises `LLMError("stopped by user")` when the caller's cancel event
is set. A truly fatal 400 (bad request, no retry will help) still raises
so the user can fix the prompt — but the caller (loop) treats it as a
normal error event, not a crash.

Notable behaviours
------------------
* Rich progress events: `notify` receives short human strings the UI can render.
* Self-healing: 400s that mention `tools` are retried once without tools; 404s
  trigger a model-list refresh and one retry with the closest match.
* Self-healing: empty replies (content null + no tool_calls) get a nudge
  retry, then a "strip tools" retry, before cooling the key.
* Self-healing: 400s that carry an API_KEY_INVALID signal are classified as
  auth, not as a bad request.
* Cancel is checked between attempts AND inside the wait loop AND inside the
  HTTP call itself.
* `classify()` distinguishes the HTTP status from the *effective* error code
  in the body.
"""
import datetime as _dt
import difflib
import hashlib
import http.client
import json
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import logs, usage, textcalls

UA = "omni-agent/4.0"


class LLMError(Exception):
    """Raised when a request cannot be completed. `kind` is machine-readable:
    'stopped' (user cancel), 'context' (prompt too long), 'config' (nothing
    configured), 'request' (the provider rejected the request), 'other'."""

    def __init__(self, msg="", kind="other"):
        super().__init__(msg)
        self.kind = kind


class Fail(Exception):
    def __init__(self, kind, msg, scope="key_model", cooldown=0, status=None):
        super().__init__(msg)
        self.kind, self.msg, self.scope, self.cooldown, self.status = kind, msg, scope, cooldown, status


MIN_RATE_COOLDOWN = 10
DEFAULT_RATE_COOLDOWN = 45
NO_TEMP = set()
# (pool, model) pairs whose upstream refused or mangled `stream: true`. We stop
# asking for streaming from those and silently use the plain request instead.
NO_STREAM = set()
_NO_TEMP_LOCK = threading.Lock()
_VERIFY_CACHE = {}

_MODEL_CACHE_MAX = 64
_NO_TEMP_MAX = 128
_VERIFY_CACHE_MAX = 64

# Backoff between full retry cycles when every key is cooling. Capped so a
# user who left the agent overnight doesn't wake to a 4-hour sleep.
BACKOFF_MIN = 2.0
BACKOFF_MAX = 60.0

# (removed) User-visible throttling was moved into the per-cycle notify.


# ---------------------------------------------------------------- classification
def _next_pacific_midnight():
    try:
        from zoneinfo import ZoneInfo
        now = _dt.datetime.now(ZoneInfo("America/Los_Angeles"))
        nxt = (now + _dt.timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        return max(60, int((nxt - now).total_seconds()))
    except Exception:
        return 6 * 3600


def _retry_after(headers, text):
    try:
        v = headers.get("Retry-After") if headers else None
        if v and re.fullmatch(r"\d+(\.\d+)?", v.strip()):
            return float(v)
    except Exception:
        pass
    m = re.search(r'retryDelay\W+(\d+(?:\.\d+)?)s', text)
    if m:
        return float(m.group(1))
    m = re.search(r"(?:retry|try again)\s*(?:in|after)\s*(\d+(?:\.\d+)?)\s*(ms|s|sec|seconds|m|min)?", text, re.I)
    if m:
        n, u = float(m.group(1)), (m.group(2) or "s").lower()
        return n / 1000 if u == "ms" else n * 60 if u.startswith("m") and u != "ms" else n
    return None


def _short(text):
    try:
        d = json.loads(text)
        if isinstance(d, list) and d:
            d = d[0]
        e = d.get("error", d) if isinstance(d, dict) else d
        if isinstance(e, dict):
            msg = e.get("message") or json.dumps(e)
            raw = (e.get("metadata") or {}).get("raw")
            return (msg + (" | " + str(raw) if raw else ""))[:300]
    except Exception:
        pass
    return re.sub(r"\s+", " ", text)[:300]


def _heal_arguments(raw):
    """Return a JSON string (valid) for `raw`, or None if unrepairable."""
    if raw is None:
        return "{}"
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False)
    if isinstance(raw, list):
        return json.dumps(raw, ensure_ascii=False)
    if not isinstance(raw, str):
        return json.dumps(raw, ensure_ascii=False)
    s = raw.strip()
    if not s:
        return "{}"
    try:
        obj = json.loads(s)
        return json.dumps(obj, ensure_ascii=False) if isinstance(obj, (dict, list)) else s
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = s.find(opener)
        if start < 0:
            continue
        depth = 0
        for i in range(start, len(s)):
            if s[i] == opener:
                depth += 1
            elif s[i] == closer:
                depth -= 1
                if depth == 0:
                    candidate = s[start:i + 1]
                    try:
                        obj = json.loads(candidate)
                        return json.dumps(obj, ensure_ascii=False)
                    except ValueError:
                        break
    fixed = re.sub(r",\s*([}\]])", r"\1", s)
    if "'" in fixed and '"' not in fixed:
        fixed = fixed.replace("'", '"')
    try:
        obj = json.loads(fixed)
        return json.dumps(obj, ensure_ascii=False) if isinstance(obj, (dict, list)) else fixed
    except ValueError:
        return None


def _normalise(msg):
    calls = msg.get("tool_calls") or []
    for c in calls:
        fn = c.get("function") or {}
        raw = fn.get("arguments", "")
        healed = _heal_arguments(raw)
        if healed is None:
            fn["arguments"] = raw if isinstance(raw, str) else json.dumps(raw)
        else:
            fn["arguments"] = healed
    return msg


def classify(status, text, headers=None, effective_code=None):
    """Return a Fail for a failed HTTP response."""
    low = text.lower()
    msg = _short(text)
    retry = _retry_after(headers, text)
    wire = status
    code = effective_code if isinstance(effective_code, int) else status
    if effective_code is not None and effective_code != status:
        prefix = f"HTTP {status} (body says {effective_code}): "
    else:
        prefix = f"HTTP {status}: " if status else ""

    if (code in (400, 401, 403)
            and ("api_key_invalid" in low
                 or "api key not valid" in low
                 or "api key expired" in low
                 or "invalid api key" in low
                 or "incorrect api key" in low
                 or "invalid_api_key" in low
                 or "reported as leaked" in low
                 or "api key was reported" in low)):
        return Fail("auth", prefix + "bad/expired/revoked key: " + msg, "key", 6 * 3600, wire)

    if code == 401:
        return Fail("auth", prefix + "bad/expired/revoked key: " + msg, "key", 6 * 3600, wire)

    if code == 402 or (re.search(r"insufficient (credits|funds|balance)|billing|payment required|credit", low)
                       and code in (400, 402, 403)):
        return Fail("billing", prefix + "billing/credits problem: " + msg, "key", 3600, wire)

    if code == 403:
        return Fail("auth", prefix + "access denied for this key: " + msg, "key", 1800, wire)

    if code in (400, 413, 422) and re.search(
            r"context[ _-]?(length|window)|maximum context|too many tokens|token limit|"
            r"prompt is too long|input is too long|reduce the length|exceeds? the (?:model'?s )?"
            r"(?:max|limit)|request too large|payload too large|string too long", low):
        return Fail("context", prefix + "prompt too long for this model: " + msg, "none", 0, wire)

    if code == 400 and "temperature" in low and re.search(r"unsupported|not support|only the default|invalid", low):
        return Fail("param", msg, "none", 0, wire)

    if code in (400, 422) and re.search(
            r"(function|tool_call|tool call|tool_choice|tools?)[^\n]{0,80}"
            r"(signature|missing|malformed|invalid|unsupported|not support|schema|parameters|argument)",
            low):
        return Fail("tools", prefix + "tool/function call rejected: " + msg, "none", 0, wire)

    if code in (400, 422) and re.search(
            r"invalid[ _]argument|malformed|parse error|invalid json|bad request|"
            r"missing (?:required )?(?:field|parameter|argument)",
            low):
        if "tool" in low or "function" in low:
            return Fail("tools", prefix + "malformed tool call: " + msg, "none", 0, wire)
        return Fail("empty_param", prefix + "malformed request: " + msg, "none", 0, wire)

    if code == 429 or "resource_exhausted" in low:
        if re.search(r"per[ _-]?day|daily|requestsperday|PerDay", text, re.I):
            return Fail("quota", prefix + "daily quota used up: " + msg, "key_model", _next_pacific_midnight(), wire)
        cd = (retry + 2) if retry is not None else DEFAULT_RATE_COOLDOWN
        return Fail("rate", prefix + "rate limited: " + msg, "key_model", min(max(cd, MIN_RATE_COOLDOWN), 900), wire)

    if code == 404 or (code in (400, 422) and re.search(
            r"(model|models/).{0,100}(not found|not exist|does not exist|is not valid|invalid model|not supported|unsupported|unknown|no endpoints)"
            r"|no endpoints found|invalid model", low)):
        return Fail("model", prefix + "model not available: " + msg, "pool_model", 600, wire)

    if code in (408, 409, 425) or (code and code >= 500):
        return Fail("server", prefix + "server error: " + msg, "pool_model", 20, wire)

    return Fail("fatal", prefix + msg, "none", 0, wire)


# ---------------------------------------------------------------- HTTP
class _AbortableSocket:
    def __init__(self, cancel_event):
        self.cancel = cancel_event
        self.sock = None
        self.conn = None
        self._lock = threading.Lock()

    def close(self):
        with self._lock:
            try:
                if self.conn is not None:
                    self.conn.close()
            except Exception:
                pass
            try:
                if self.sock is not None:
                    self.sock.close()
            except Exception:
                pass


def _parse_base_url(base_url):
    u = urllib.parse.urlparse(base_url)
    scheme = u.scheme or "http"
    host = u.hostname or "localhost"
    port = u.port or (443 if scheme == "https" else 80)
    path = (u.path or "").rstrip("/")
    return scheme, host, port, path


def _post_json_live(url, headers, body, timeout, cancel):
    scheme, host, port, path = _parse_base_url(url)
    if not path.endswith("/chat/completions") and "/chat/completions" not in path:
        _, _, _, full_path = _parse_base_url(url)
        path = full_path

    conn = None
    holder = _AbortableSocket(cancel)
    try:
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        holder.conn = conn
        conn.connect()
        try:
            holder.sock = conn.sock
        except AttributeError:
            holder.sock = None

        body_bytes = json.dumps(body).encode()
        hdrs = dict(headers)
        hdrs["Content-Length"] = str(len(body_bytes))
        conn.putrequest("POST", path, skip_accept_encoding=True)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        conn.send(body_bytes)

        resp = conn.getresponse()
        status = resp.status
        resp_headers = dict(resp.getheaders())
        data = resp.read()
        try:
            text = data.decode("utf-8", "replace")
        except Exception:
            text = ""
        return status, resp_headers, text
    except (socket.timeout, TimeoutError) as e:
        raise Fail("network", f"network error: timeout after {timeout}s ({e})", "pool_model", 15)
    except (ConnectionError, OSError) as e:
        raise Fail("network", f"network error: {e}", "pool_model", 15)
    except Exception as e:
        raise Fail("network", f"network error: {e}", "pool_model", 15)
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass


def _post_json_abortable(url, headers, body, timeout, cancel):
    if cancel is None:
        return _post_json_urllib(url, headers, body, timeout)

    box = {}

    def run():
        try:
            box["v"] = _post_json_live(url, headers, body, timeout, cancel)
        except Fail as e:
            box["fail"] = e
        except BaseException as e:
            box["e"] = e

    t = threading.Thread(target=run, daemon=True, name="llm-http")
    t.start()

    while t.is_alive():
        if cancel.is_set():
            for _ in range(40):
                if not t.is_alive():
                    break
                time.sleep(0.025)
            raise Fail("network", "stopped by user", "none", 0)
        t.join(0.1)

    if "fail" in box:
        raise box["fail"]
    if "e" in box:
        raise box["e"]
    return box["v"]


def _post_json_urllib(url, headers, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            txt = e.read().decode("utf-8", "replace")
        except Exception:
            txt = ""
        finally:
            e.close()
        return e.code, dict(e.headers), txt
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise Fail("network", f"network error: {reason}", "pool_model", 15)
    except Exception as e:
        raise Fail("network", f"network error: {e}", "pool_model", 15)


# ---------------------------------------------------------------- streaming
class _StreamAcc:
    """Accumulates OpenAI-style SSE chunks into one chat.completion message."""

    def __init__(self, on_delta=None):
        self.content = []
        self.reasoning = []
        self.calls = {}          # index -> {"id","name","args"}
        self.finish = None
        self.usage = None
        self.on_delta = on_delta
        self.emitted = False
        self.model = None

    def feed(self, chunk):
        if not isinstance(chunk, dict):
            return
        if chunk.get("model"):
            self.model = chunk["model"]
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        for ch in chunk.get("choices") or []:
            if not isinstance(ch, dict):
                continue
            d = ch.get("delta") or ch.get("message") or {}
            txt = d.get("content")
            if isinstance(txt, str) and txt:
                self.content.append(txt)
                self._emit("content", txt)
            rs = d.get("reasoning_content") or d.get("reasoning")
            if isinstance(rs, str) and rs:
                self.reasoning.append(rs)
                self._emit("reasoning", rs)
            for tc in d.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                idx = tc.get("index")
                if idx is None:
                    idx = len(self.calls)
                slot = self.calls.setdefault(idx, {"id": "", "name": "", "args": []})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                if isinstance(tc.get("extra_content"), dict):
                    # Gemini 3 "thought signature": must be echoed back with the call.
                    slot["extra"] = _merge_extra(slot.get("extra"), tc["extra_content"])
                fn = tc.get("function") or {}
                if fn.get("name"):
                    # Some gateways repeat the whole name in every chunk.
                    if not slot["name"] or not slot["name"].endswith(fn["name"]):
                        slot["name"] += fn["name"]
                a = fn.get("arguments")
                if isinstance(a, str):
                    slot["args"].append(a)
                elif isinstance(a, (dict, list)):
                    slot["args"] = [json.dumps(a)]
            if ch.get("finish_reason"):
                self.finish = ch["finish_reason"]

    def _emit(self, kind, text):
        if self.on_delta is None:
            return
        self.emitted = True
        try:
            self.on_delta(kind, text)
        except Exception:
            pass

    def message(self):
        msg = {"role": "assistant", "content": "".join(self.content) or None}
        if self.calls:
            calls = []
            for i, idx in enumerate(sorted(self.calls)):
                c = self.calls[idx]
                if not c["name"]:
                    continue
                call = {"id": c["id"] or f"call_s{i}", "type": "function",
                        "function": {"name": c["name"], "arguments": "".join(c["args"]) or "{}"}}
                if c.get("extra"):
                    call["extra_content"] = c["extra"]
                calls.append(call)
            if calls:
                msg["tool_calls"] = calls
        if self.reasoning:
            msg["reasoning_content"] = "".join(self.reasoning)
        return msg

    def completion(self):
        out = {"choices": [{"index": 0, "message": self.message(),
                            "finish_reason": self.finish or "stop"}]}
        if self.usage:
            out["usage"] = self.usage
        if self.model:
            out["model"] = self.model
        return out


def iter_sse(resp):
    """Yield decoded JSON objects (or the string '[DONE]') from an SSE body."""
    buf = []
    while True:
        line = resp.readline()
        if not line:
            break
        line = line.decode("utf-8", "replace").rstrip("\r\n")
        if line == "":
            if buf:
                data = "\n".join(buf)
                buf = []
                if data.strip() == "[DONE]":
                    yield "[DONE]"
                    return
                try:
                    yield json.loads(data)
                except ValueError:
                    continue
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            buf.append(line[5:].lstrip())
    if buf:
        data = "\n".join(buf)
        if data.strip() != "[DONE]":
            try:
                yield json.loads(data)
            except ValueError:
                pass


def open_upstream(url, headers, body, timeout, cancel=None):
    """POST `body` and return (conn, resp). The caller owns closing `conn`.

    A watcher thread closes the socket as soon as `cancel` is set, which
    unblocks any pending read — that is what makes Stop instant even in
    the middle of a long stream.
    """
    scheme, host, port, path = _parse_base_url(url)
    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = cls(host, port, timeout=timeout)
    data = json.dumps(body).encode()
    hdrs = dict(headers)
    hdrs["Content-Length"] = str(len(data))
    hdrs.setdefault("Accept", "text/event-stream, application/json")
    try:
        conn.request("POST", path, body=data, headers=hdrs)
        resp = conn.getresponse()
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise
    return conn, resp


class _CancelWatch:
    def __init__(self, conn, cancel):
        self.done = threading.Event()
        self.conn = conn
        self.cancel = cancel
        if cancel is not None:
            threading.Thread(target=self._run, daemon=True, name="llm-cancel").start()

    def _run(self):
        while not self.done.is_set():
            if self.cancel.wait(0.2):
                if not self.done.is_set():
                    try:
                        self.conn.close()
                    except Exception:
                        pass
                return

    def stop(self):
        self.done.set()


def _post_stream(url, headers, body, timeout, cancel, acc):
    """Streaming counterpart of _post_json_abortable.

    `acc` is a caller-owned _StreamAcc (so the caller can see whether any
    text reached the UI even when this raises). Returns (status, headers,
    text, acc). `text` is the error body for a
    non-200, or a synthesised non-streaming completion JSON for a 200 — so
    the caller's existing parse/classify path is unchanged.
    """
    conn = None
    watch = None
    try:
        try:
            conn, resp = open_upstream(url, headers, body, timeout, cancel)
        except (socket.timeout, TimeoutError) as e:
            raise Fail("network", f"network error: timeout after {timeout}s ({e})", "pool_model", 15)
        except Exception as e:
            raise Fail("network", f"network error: {e}", "pool_model", 15)
        watch = _CancelWatch(conn, cancel)
        status = resp.status
        rh = dict(resp.getheaders())
        ctype = (rh.get("Content-Type") or rh.get("content-type") or "").lower()
        if status != 200 or "event-stream" not in ctype:
            try:
                raw = resp.read()
            except Exception as e:
                if cancel is not None and cancel.is_set():
                    raise Fail("network", "stopped by user", "none", 0)
                raise Fail("network", f"network error: {e}", "pool_model", 15)
            return status, rh, raw.decode("utf-8", "replace"), acc
        try:
            for ev in iter_sse(resp):
                if ev == "[DONE]":
                    break
                if isinstance(ev, dict) and ev.get("error") and not ev.get("choices"):
                    err = ev["error"]
                    code = err.get("code") if isinstance(err, dict) else None
                    raise classify(code if isinstance(code, int) else 500, json.dumps(ev), rh)
                acc.feed(ev)
        except Fail:
            raise
        except Exception as e:
            if cancel is not None and cancel.is_set():
                raise Fail("network", "stopped by user", "none", 0)
            raise Fail("network", f"stream interrupted: {e}", "pool_model", 15)
        if cancel is not None and cancel.is_set():
            raise Fail("network", "stopped by user", "none", 0)
        return 200, rh, json.dumps(acc.completion()), acc
    finally:
        if watch:
            watch.stop()
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass


def _get_json(url, headers, timeout=20):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _headers(p):
    h = {"Content-Type": "application/json", "User-Agent": UA}
    if p.api_key:
        h["Authorization"] = f"Bearer {p.api_key}"
    return h


_SKIP_SIG = "skip_thought_signature_validator"


def _merge_extra(old, new):
    out = json.loads(json.dumps(old or {}))
    for k, v in (new or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def _is_gemini(p, model):
    return ("generativelanguage.googleapis.com" in (getattr(p, "base_url", "") or "")
            or "gemini" in (model or "").lower())


def _has_sig(c):
    return bool(((c.get("extra_content") or {}).get("google") or {}).get("thought_signature"))


def _gemini_messages(messages, force=False):
    """Gemini 3 insists that every replayed function call carries its thought
    signature. Ours are echoed when the model sent them; for calls that have none
    (old chats, calls produced by another model after a failover) Google documents
    a dummy value that skips the check."""
    out = []
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                if force or not _has_sig(c):
                    c = dict(c, extra_content=_merge_extra(c.get("extra_content"),
                                                           {"google": {"thought_signature": _SKIP_SIG}}))
                calls.append(c)
            m = dict(m, tool_calls=calls)
        out.append(m)
    return out


def _strip_extra(messages):
    out = []
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            m = dict(m, tool_calls=[{k: v for k, v in c.items() if k != "extra_content"} for c in m["tool_calls"]])
        out.append(m)
    return out


def _prepare_body(p, model, body):
    """Provider-specific message fix-ups applied to a copy of the request."""
    if _is_gemini(p, model):
        body["messages"] = _gemini_messages(body.get("messages") or [])
    else:
        # Other providers may reject unknown keys: never leak Gemini's extras to them.
        body["messages"] = _strip_extra(body.get("messages") or [])
    return body



# ---------------------------------------------------------------- images
# (pool, model) pairs that turned out not to accept pictures / tools / effort.
NO_VISION = set()
NO_TOOLS = set()
NO_EFFORT = set()
MAX_LIVE_IMAGES = 8           # older pictures are replaced by a short note
_SEES = re.compile(
    r"vision|[-_/]vl\b|\bvl[-_\d]|omni|gemini|gemma-?[34]|gpt-4o|gpt-4\.1|gpt-4-turbo|gpt-[5-9]|chatgpt|\bo[134](?:$|-(?!mini))|claude|"
    r"pixtral|llava|minicpm-v|llama-?4|llama-3\.2-(?:11|90)b|mistral-(?:small-3\.[1-9]|medium-3|large-3)|grok-(?:[4-9]|2-vision)|"
    r"glm-\d(?:\.\d)?v|qvq|internvl|moondream|kimi-k2\.[5-9]|kimi-vl|nova-(?:lite|pro|premier)|phi-[34].*(?:vision|multimodal)|qwen-?3\.[5-9]", re.I)
_BLIND = re.compile(
    r"llama-?3\.[13]|llama-3\.2-[13]b|deepseek|mixtral|codestral|devstral|gpt-3\.5|gpt-oss|o1-mini|o3-mini|qwen-?(?:2\.5|3)?-?coder|"
    r"qwq|kimi-k2(?!\.)|command-|starcoder|codellama|glm-\d(?:\.\d)?(?:$|-(?:air|flash|plus))|minimax-m|embed|whisper|tts", re.I)
_VISION_ERR = re.compile(r"image|vision|multi-?modal|image_url|content.{0,40}(?:must be|should be|expected).{0,20}string|"
                         r"invalid type: sequence, expected a string", re.I)
_TOOLS_ERR = re.compile(r"(?:does not|doesn't|not) support (?:tool|function)|support tool use|tools? (?:use |calling )?(?:is|are) not (?:supported|available|enabled)|"
                        r"(?:function|tool) calling (?:is )?not|no endpoints found that support tool", re.I)
_EFFORT_OK = re.compile(r"gpt-[5-9]|gpt-oss|(?:^|/)o[134]\b|gemini-(?:2\.5|[3-9])|grok-(?:3-mini|[4-9])|qwen-?3|magistral", re.I)
_bridge_cache: dict = {}
_bridging = threading.local()


def sees(pool, model):
    """True / False when known, None when it has to be tried."""
    if (pool, model) in NO_VISION:
        return False
    if _SEES.search(model or ""):
        return True
    return False if _BLIND.search(model or "") else None


def _vision_routes(cfg, skip):
    pm, out = cfg.providers, []
    for pool, ps in pm.pools():
        models = list(pm.model_chain(pool))
        for p in ps[:1]:
            models += [m for m in (p.models or []) if _SEES.search(m)
                       and not re.search(r"embed|image-gen|imagen|audio|tts|live|veo|realtime", m, re.I)][:6]
        for m in dict.fromkeys(models):
            if (pool, m) != skip and sees(pool, m):
                out.append((pool, m))
    return out


def describe_image(cfg, path, name, question="", skip=None, notify=None):
    """Have another of the user's models look at a picture and put it in words."""
    from . import media
    try:
        url = media.data_url(path)
        key = (media.digest(path), " ".join(question.split())[:200])
    except ValueError as e:
        return f"[image {name}: {e}]"
    if key in _bridge_cache:
        return _bridge_cache[key]
    screen = "screen" in (name or "").lower()
    ask = ("Another model that cannot see will rely entirely on your description of this image. Be complete and literal.\n"
           "1. What it is, in one sentence.\n2. ALL text in it, copied exactly, in reading order.\n"
           "3. Layout, objects, people's visible actions, colours, and for charts or tables every readable value.\n"
           + ("4. Every clickable or typable control with its label and the pixel coordinates of its centre as (x, y).\n" if screen else "")
           + (f"5. Anything that helps answer this request: {question[:600]}\n" if question else "")
           + "State what is unreadable instead of guessing.")
    pm = cfg.providers
    for pool, model in _vision_routes(cfg, skip):
        for p in pm.pick_order(pool, model)[:3]:
            if pm.health.state(p, model):
                continue
            _bridging.on = True
            try:
                msg = _attempt(cfg, p, model, {"messages": [{"role": "user", "content": [
                    {"type": "text", "text": ask}, {"type": "image_url", "image_url": {"url": url}}]}]})
            except Fail as f:
                logs.warn(f"vision bridge {p.name}/{model}: {f.msg[:160]}")
                if f.kind in ("rate", "quota", "auth", "billing"):
                    pm.health.mark(p, model, f.scope, f.kind, f.cooldown, f.msg)
                continue
            finally:
                _bridging.on = False
            text = f"[image {name}, described by {model} because the current model cannot see images]\n{msg.get('content') or ''}\n[end of image {name}]"
            if len(_bridge_cache) > 200:
                _bridge_cache.pop(next(iter(_bridge_cache)))
            _bridge_cache[key] = text
            return text
    return (f"[image {name}: NOT VISIBLE. The current model cannot see images and no other configured model can. Tell the user "
            f"plainly that you cannot see it, and that adding a key for a model with vision (a free Gemini key works) fixes this. "
            f"Do not guess what it shows.]")


def _apply_images(cfg, p, model, messages):
    """Expand `images` into real image parts, or into words for models that cannot see."""
    idx = [i for i, m in enumerate(messages) if m.get("images")]
    if not idx:
        return messages, False
    from . import media
    blind = sees(p.pool, model) is False
    question = next((str(m.get("content"))[:600] for m in reversed(messages)
                     if m.get("role") == "user" and not str(m.get("content")).startswith("[image")), "")
    left, out, sent = MAX_LIVE_IMAGES, list(messages), False
    for i in reversed(idx):
        m = dict(messages[i])
        imgs = m.pop("images")
        text = str(m.get("content") or "")
        parts, notes = [], []
        for im in reversed(imgs):
            if left <= 0:
                notes.insert(0, f"[older image {im.get('name')} no longer shown; view_image can open {im.get('path')} again]")
                continue
            left -= 1
            if blind:
                notes.insert(0, describe_image(cfg, im["path"], im.get("name") or "image", question, (p.pool, model)))
                continue
            try:
                parts.insert(0, {"type": "image_url", "image_url": {"url": media.data_url(im["path"])}})
            except ValueError as e:
                notes.insert(0, f"[image {im.get('name')}: {e}]")
        text = "\n".join([text] + notes).strip()
        if parts:
            sent = True
            m["content"] = ([{"type": "text", "text": text}] if text else []) + parts
        else:
            m["content"] = text
        out[i] = m
    return out, sent

def _attempt_inner(cfg, p, model, base, cancel=None, on_delta=None):
    nudged = False
    stripped_tools = False
    tool_names = [t["function"]["name"] for t in base.get("tools") or []]
    for _ in range(9):
        body = _prepare_body(p, model, dict(base, model=model))
        effort = body.pop("_effort", None)
        body["messages"], has_images = _apply_images(cfg, p, model, body["messages"])
        as_text = bool(tool_names) and (p.pool, model) in NO_TOOLS
        if as_text:
            body["messages"] = textcalls.encode(body["messages"], base["tools"])
            body.pop("tools", None)
            body.pop("tool_choice", None)
        if effort and _EFFORT_OK.search(model or "") and (p.pool, model) not in NO_EFFORT:
            body["reasoning_effort"] = effort
        if stripped_tools:
            body.pop("tools", None)
            body.pop("tool_choice", None)
        with _NO_TEMP_LOCK:
            no_temp = (p.pool, model) in NO_TEMP
            no_stream = (p.pool, model) in NO_STREAM
        if not no_temp:
            body["temperature"] = cfg.temperature

        if nudged:
            msgs = list(body.get("messages") or [])
            # `user`, not `system`: several providers (Anthropic-compat,
            # Mistral, some OpenRouter routes) reject a system message that
            # is not first.
            msgs.append({
                "role": "user",
                "content": (
                    "[system note] Your previous reply was empty. Respond now "
                    "with either a tool call or a non-empty assistant message."
                ),
            })
            body["messages"] = msgs

        want_stream = (on_delta is not None and getattr(cfg, "stream", True)
                       and not no_stream)
        url = p.base_url + "/chat/completions"
        acc = None
        if want_stream:
            body["stream"] = True
            acc = _StreamAcc(on_delta)
            try:
                status, headers, text, _ = _post_stream(
                    url, _headers(p), body, cfg.timeout, cancel, acc)
            except Fail:
                # Partial text may already be on the user's screen: tell the
                # UI to discard it before the retry on another key starts.
                if acc.emitted:
                    try:
                        on_delta("reset", "")
                    except Exception:
                        pass
                raise
        else:
            body.pop("stream", None)
            status, headers, text = _post_json_abortable(
                url, _headers(p), body, cfg.timeout, cancel)

        if status == 200:
            try:
                data = json.loads(text)
            except ValueError:
                raise Fail("server", "gateway returned invalid JSON", "pool_model", 15)
            if isinstance(data, dict) and data.get("choices"):
                choice = data["choices"][0] or {}
                msg = choice.get("message") or {}
                finish = (choice.get("finish_reason") or "").lower()
                if isinstance(msg.get("content"), list):      # some gateways return content parts
                    msg["content"] = "".join(str(x.get("text") or "") for x in msg["content"] if isinstance(x, dict))
                _split_thinking(msg)
                if tool_names and not msg.get("tool_calls") and msg.get("content"):
                    clean, rescued = textcalls.rescue(msg["content"], tool_names)
                    if rescued:
                        msg["content"], msg["tool_calls"] = clean, rescued
                has_content = bool((msg.get("content") or "").strip())
                has_calls = bool(msg.get("tool_calls"))
                if has_content or has_calls:
                    out = _normalise(msg)
                    if isinstance(data.get("usage"), dict):
                        out["usage"] = data["usage"]
                    out["finish_reason"] = finish
                    # Non-streaming path: deliver the text in one go so the
                    # UI code has a single contract.
                    if on_delta is not None and (acc is None or not acc.emitted) and has_content:
                        try:
                            on_delta("content", msg.get("content") or "")
                        except Exception:
                            pass
                    return out

                if not nudged and not stripped_tools:
                    nudged = True
                    continue
                if not stripped_tools:
                    stripped_tools = True
                    nudged = False
                    continue
                if finish == "length":
                    raise Fail("empty_param",
                               "model returned an empty reply (finish_reason=length); "
                               "increase max_tokens or use a different model",
                               "none", 0)
                raise Fail("empty", "model returned an empty reply", "none", 0)

            err = data.get("error") if isinstance(data, dict) else None
            code = err.get("code") if isinstance(err, dict) else None
            if isinstance(code, int):
                raise classify(status, text, headers, effective_code=code)
            raise classify(status, text, headers)

        if has_images and status in (400, 404, 415, 422, 500, 501) and _VISION_ERR.search(text) \
                and not getattr(_bridging, "on", False):
            logs.notice(f"{p.pool}/{model} does not accept images; describing them with another model instead")
            NO_VISION.add((p.pool, model))
            continue
        if has_images and getattr(_bridging, "on", False) and _VISION_ERR.search(text):
            NO_VISION.add((p.pool, model))
        if body.get("tools") and status in (400, 404, 422, 500, 501) and _TOOLS_ERR.search(text):
            logs.notice(f"{p.pool}/{model} has no native tool calling; using the text protocol")
            NO_TOOLS.add((p.pool, model))
            continue
        if "reasoning_effort" in body and status in (400, 422) and re.search(r"reasoning|effort|thinking", text, re.I):
            NO_EFFORT.add((p.pool, model))
            continue
        f = classify(status, text, headers)
        if f.kind == "param":
            with _NO_TEMP_LOCK:
                if (p.pool, model) not in NO_TEMP:
                    NO_TEMP.add((p.pool, model))
                    if len(NO_TEMP) > _NO_TEMP_MAX:
                        oldest = next(iter(NO_TEMP))
                        NO_TEMP.discard(oldest)
            continue
        if want_stream and status in (400, 404, 405, 415, 422, 501) and re.search(
                r"\bstream", text, re.I):
            with _NO_TEMP_LOCK:
                NO_STREAM.add((p.pool, model))
            continue
        # Structural 'tools' errors are never retryable here. Every key
        # will 400 identically, and the caller (chat_ex) has its own
        # structural-error handling. Retrying without tools would
        # silently strip the model's ability to call tools — worse
        # than failing loudly.
        raise f
    raise Fail("fatal", "model keeps rejecting the request parameters", "none", 0)


def _split_thinking(msg):
    """Move <think>...</think> blocks (DeepSeek, Qwen, ...) out of the answer."""
    c = msg.get("content")
    if not isinstance(c, str) or "</think" not in c.lower():
        return
    m = re.match(r"(?is)\s*(?:<think(?:ing)?>)?(.*?)</think(?:ing)?>\s*", c)
    if m:
        msg["reasoning_content"] = (msg.get("reasoning_content") or "") + m.group(1).strip()
        msg["content"] = c[m.end():]


def _attempt(cfg, p, model, base, cancel=None, on_delta=None):
    """One request to one key+model, recorded in the usage ledger."""
    t0 = time.time()
    try:
        msg = _attempt_inner(cfg, p, model, base, cancel=cancel, on_delta=on_delta)
    except Fail as f:
        if f.msg != "stopped by user":
            try:
                usage.record(p.pool, p.name, model, False, int((time.time() - t0) * 1000),
                             kind=f.kind, note=f.msg)
            except Exception:
                pass
        raise
    try:
        usage.record(p.pool, p.name, model, True, int((time.time() - t0) * 1000), msg.get("usage"))
    except Exception:
        pass
    return msg


# ---------------------------------------------------------------- public API
def ping(p, cfg, model=None):
    try:
        return _attempt(cfg, p, model or p.model,
                        {"messages": [{"role": "user", "content": "Reply with the word pong."}],
                         "max_tokens": 64})
    except Fail as f:
        if f.kind == "empty":
            return {"content": "(key works - model sent an empty reply to the tiny test)"}
        raise LLMError(f.msg)


def probe(cfg, p, model=None):
    pm, model = cfg.providers, (model or p.model)
    try:
        msg = _attempt(cfg, p, model,
                       {"messages": [{"role": "user", "content": "Reply with the word pong."}],
                        "max_tokens": 64})
        pm.health.clear(name=p.name)
        pm.health.ok(p)
        return True, "ok", str(msg.get("content") or "")[:60]
    except Fail as f:
        if f.kind == "empty":
            pm.health.clear(name=p.name)
            return True, "ok", "(key works)"
        pm.health.mark(p, model, f.scope, f.kind, f.cooldown, f.msg)
        return False, f.kind, f.msg


def probe_model(cfg, p, model):
    """Like probe() but for an arbitrary model on a provider. Used by
    Manager.pick_auto_models to verify a candidate actually answers."""
    msg = _attempt(cfg, p, model,
                   {"messages": [{"role": "user", "content": "Reply with the word pong."}],
                    "max_tokens": 64})
    return msg


def _stderr(text):
    print("  ! " + text, file=sys.stderr)


def _progress_payload(pool, model, key_name, kind, remaining, log):
    recent = []
    for e in log[-5:]:
        try:
            recent.append(f"{e[2]} [{e[1]}] -> {e[3]}")
        except Exception:
            continue
    detail = f"{len(log)} attempt(s) so far, {remaining:.0f}s left before retry"
    return {"title": "All keys busy", "detail": detail, "recent": recent,
            "route": f"{pool} · {model}"}


def sanitize_messages(messages):
    """Return a copy of `messages` that every provider will accept.

    * assistant `tool_calls` that have no matching `tool` reply get a
      synthetic one (a crash or Stop mid-turn would otherwise leave the
      chat permanently un-sendable: every later request 400s);
    * `tool` replies whose call id is not announced by the preceding
      assistant message are dropped;
    * `system` messages that are not first are re-labelled `user` notes
      (Anthropic/Mistral/Gemini-compat reject them);
    * empty-content assistant messages without tool calls are dropped.
    The caller's list is never mutated.
    """
    out = []
    pending = {}           # call id -> index of the assistant message awaiting it
    i = 0
    msgs = [m for m in (messages or []) if isinstance(m, dict)]

    def close_pending():
        for cid in list(pending):
            out.append({"role": "tool", "tool_call_id": cid,
                        "content": "ERROR: tool call was interrupted before it returned."})
            pending.pop(cid, None)

    for m in msgs:
        role = m.get("role")
        if role == "tool":
            cid = m.get("tool_call_id")
            if cid in pending:
                pending.pop(cid)
                out.append(m)
            continue                      # orphan tool reply: drop
        if pending:
            close_pending()
        if role == "assistant":
            calls = m.get("tool_calls") or []
            if not calls and not str(m.get("content") or "").strip():
                continue
            if calls:
                fixed = []
                for k, c in enumerate(calls):
                    if not isinstance(c, dict):
                        continue
                    c = dict(c)
                    c.setdefault("type", "function")
                    if not c.get("id"):
                        c["id"] = f"call_fix_{len(out)}_{k}"
                    fixed.append(c)
                m = dict(m, tool_calls=fixed, content=m.get("content") or "")
                for c in fixed:
                    pending[c["id"]] = True
            else:
                m = dict(m)
            # keys some strict gateways reject
            m.pop("reasoning_content", None)
            m.pop("usage", None)
            m.pop("finish_reason", None)
            out.append(m)
        elif role == "system" and out:
            out.append({"role": "user", "content": "[system note] " + str(m.get("content") or "")})
        else:
            out.append(m)
    if pending:
        close_pending()
    # Whitelist the keys strict gateways accept, and fold runs of plain
    # user messages (a compaction summary followed by the real request, a
    # system note, ...) into one: some providers insist on alternation.
    clean = []
    for m in out:
        keep = {k: m[k] for k in ("role", "content", "tool_calls", "tool_call_id", "name", "images") if k in m}
        if not keep.get("images"):
            keep.pop("images", None)
        if (clean and keep.get("role") == "user" and clean[-1].get("role") == "user"
                and isinstance(clean[-1].get("content"), str)
                and isinstance(keep.get("content"), str)):
            clean[-1] = dict(clean[-1], content=clean[-1]["content"] + "\n\n" + keep["content"])
            if keep.get("images"):
                clean[-1]["images"] = list(clean[-1].get("images") or []) + list(keep["images"])
        else:
            clean.append(keep)
    return clean


def chat_ex(cfg, messages, tools=None, notify=None, cancel=None, on_progress=None,
            task: str | None = None, on_delta=None, effort=None, avoid=None, patience=None):
    """Returns (assistant_message, route).

    `effort` is passed to models that support a reasoning effort setting.
    `avoid` is a (pool, model) to try last: used to get a second opinion from
    a different model than the one that wrote the answer.
    `patience` caps the seconds spent waiting for a busy key. Optional calls
    (fact-check, review, titles) pass it so they can never hold up an answer.

    `task` is a coarse bucket (chat, code-edit, code-read, shell, file-ops,
    research, office). When given, pick_order uses it to pre-route to the
    model with the best learning record for that task.

    Retries forever (with capped backoff) on transient failures (rate
    limits, quotas, network errors) until either the request succeeds or
    `cancel` is set. Structural failures — bad tool schemas, invalid
    parameters, malformed responses — raise LLMError immediately so the
    caller can surface them as a clear error event instead of looping.
    """
    pm = cfg.providers
    notify = notify or _stderr
    progress = on_progress or (lambda payload: None)
    messages = sanitize_messages(messages)
    base = {"messages": messages}
    if tools:
        base["tools"] = tools
        base["tool_choice"] = "auto"
    if effort:
        base["_effort"] = effort

    backoff = BACKOFF_MIN
    waited_notice = False
    attempt_round = 0

    # Structural errors set this and break out of BOTH loops.
    structural_error: str | None = None
    structural_kind = "request"

    while structural_error is None:
        if cancel is not None and cancel.is_set():
            raise LLMError("stopped by user", kind="stopped")
        attempt_round += 1
        pools = pm.pools()
        if not pools:
            # Nothing configured. This is not retryable — the user has to add
            # a key. Raise a clear error (the loop renders it as a note).
            raise LLMError("No provider configured. Add keys in the UI or:  /add openrouter YOUR_KEY", kind="config")
        log = []
        attempted_model_refresh = set()
        if avoid and len(pools) > 1:
            pools = sorted(pools, key=lambda x: x[0] == avoid[0])

        # Set by structural-error branches below to break out of the
        # nested for-loops cleanly. `None` = keep trying.
        broke_out = False

        for pi, (pool, _) in enumerate(pools):
            if broke_out:
                # One service rejected the request. Another may accept it (different
                # context window, schema rules ...), so try the next pool first.
                broke_out = False
            chain = pm.model_chain(pool)
            if avoid and avoid[0] == pool:
                chain = sorted(chain, key=lambda m: m == avoid[1])
            for mi, model in enumerate(chain):
                if broke_out:
                    break
                for p in pm.pick_order(pool, model, task=task):
                    if broke_out:
                        break
                    if cancel is not None and cancel.is_set():
                        raise LLMError("stopped by user", kind="stopped")
                    st = pm.health.state(p, model)
                    if st:
                        log.append((pool, model, p.name, st["kind"], st["reason"], st["remaining"]))
                        if st["scope"] == "pool_model":
                            break
                        continue
                    try:
                        msg = _attempt(cfg, p, model, base, cancel=cancel, on_delta=on_delta)
                    except Fail as f:
                        # --- Structural errors that no retry will fix ---
                        # Set structural_error; the outer while loop checks
                        # it and breaks. Do NOT raise inside the loop — an
                        # LLMError raised here would be caught by nothing
                        # and the outer `while True` would just start a new
                        # cycle. That was the "stuck forever" bug.
                        if f.kind == "context":
                            logs.warn(f"context too long on {p.name}/{model}: {f.msg[:160]}")
                            structural_error = (
                                "The conversation is too long for this model's context "
                                "window.")
                            structural_kind = "context"
                            broke_out = True
                            break

                        if f.kind == "tools" and any(m.get("tool_calls") for m in messages):
                            # One recovery pass: some providers want the dummy
                            # signature everywhere, others want no extras at all.
                            for variant in (_gemini_messages(messages, force=True), _strip_extra(messages)):
                                try:
                                    vb = dict(base, messages=variant)
                                    msg = _attempt(cfg, p, model, vb, cancel=cancel, on_delta=on_delta)
                                    pm.health.ok(p)
                                    pm.note_used(pool, p.name)
                                    return msg, {"provider": p.name, "pool": pool, "model": model,
                                                 "fallback": True, "reason": "healed-tool-request"}
                                except Fail as f2:
                                    f = f2
                                    if f.kind != "tools":
                                        break

                        if f.kind == "tools":
                            logs.error(
                                f"structural tool-schema error from {p.name} "
                                f"({model}): {f.msg}"
                            )
                            structural_error = (
                                "The model rejected the tool request. The provider said: "
                                + re.sub(r"\s+", " ", f.msg)[:300]
                            )
                            broke_out = True
                            break

                        if f.kind == "fatal":
                            logs.error(f"fatal request error on {p.name}/{model}: {f.msg}")
                            structural_error = (
                                "The model rejected the request. This usually means "
                                "the prompt is too long or contains an unsupported "
                                "field. Try shortening it or switching models."
                            )
                            broke_out = True
                            break

                        if f.kind == "empty_param":
                            logs.error(f"empty_param from {p.name}/{model}: {f.msg}")
                            structural_error = (
                                "The model returned a malformed response. "
                                "Try a different model or shorten the prompt."
                            )
                            broke_out = True
                            break

                        # --- Transient errors: try a model swap, then
                        # cooldown this key+model and try the next key ---
                        if f.kind == "model" and pool not in attempted_model_refresh:
                            attempted_model_refresh.add(pool)
                            try:
                                pm.refresh_models(p.name, force=True)
                                fresh = p.models or []
                                close = difflib.get_close_matches(model, fresh, n=1, cutoff=0.4)
                                if close and close[0] != model:
                                    notify(f"{model} not available on {pool}; retrying with {close[0]}")
                                    try:
                                        msg = _attempt(cfg, p, close[0], base, cancel=cancel, on_delta=on_delta)
                                        pm.health.ok(p)
                                        pm.note_used(pool, p.name)
                                        return msg, {"provider": p.name, "pool": pool,
                                                     "model": close[0], "fallback": True,
                                                     "reason": "model-swapped-after-404"}
                                    except Fail as f2:
                                        f = f2
                            except Exception:
                                pass

                        if f.kind in ("empty", "empty_param"):
                            try:
                                healed_msgs = list(messages) + [{
                                    "role": "user",
                                    "content": (
                                        "[system note] Your previous attempt produced an "
                                        "empty or malformed reply. Please respond again "
                                        "with either a valid tool call or a non-empty "
                                        "assistant message."
                                    ),
                                }]
                                healed_base = {"messages": healed_msgs}
                                if tools:
                                    healed_base["tools"] = tools
                                    healed_base["tool_choice"] = "auto"
                                msg = _attempt(cfg, p, model, healed_base, cancel=cancel, on_delta=on_delta)
                                pm.health.ok(p)
                                pm.note_used(pool, p.name)
                                return msg, {"provider": p.name, "pool": pool,
                                             "model": model, "fallback": True,
                                             "reason": "retried-after-empty"}
                            except Fail as f2:
                                f = f2

                        pm.health.mark(p, model, f.scope, f.kind, f.cooldown, f.msg)
                        log.append((pool, model, p.name, f.kind, f.msg, f.cooldown))
                        # Backend only. The chat never sees key names or raw errors.
                        logs.warn(f"{p.name} [{model}] {f.kind}: {f.msg[:180]}")
                        if f.scope == "pool_model":
                            break  # this model is bad for the whole pool; next model
                        if f.scope == "none":
                            continue  # parameter error on this key/model; next key
                        # ---- same-key model swap (rate/quota on this key
                        # but a different model on the same key may work) ----
                        if f.scope == "key_model" and f.kind in ("rate", "quota"):
                            for alt in pm.fallbacks(pool):
                                if alt == model:
                                    continue
                                st_alt = pm.health.state(p, alt)
                                if st_alt:
                                    continue
                                try:
                                    logs.notice(f"{p.name}: trying fallback '{alt}' on same key…")
                                    msg = _attempt(cfg, p, alt, base, cancel=cancel, on_delta=on_delta)
                                    pm.health.ok(p)
                                    pm.note_used(pool, p.name)
                                    notify("Using an alternate model on the same key…")
                                    return msg, {"provider": p.name, "pool": pool,
                                                 "model": alt, "fallback": True,
                                                 "reason": "same-key-model-swap"}
                                except Fail as f2:
                                    logs.warn(f"{p.name} [{alt}] swap failed: {f2.kind}: {f2.msg[:120]}")
                                    pm.health.mark(p, alt, f2.scope, f2.kind, f2.cooldown, f2.msg)
                                    continue
                        if broke_out:
                            break
                        continue
                    # Also catch broke_out on the success path (only hit
                    # when the previous iteration set it but the next
                    # model/key succeeded — we still want to bail because
                    # a structural error is unrecoverable).
                    if broke_out:
                        break
                    structural_error = None
                    pm.health.ok(p)
                    pm.note_used(pool, p.name)
                    reason = "primary" if (pi == 0 and mi == 0) else \
                             ("model-fallback" if mi > 0 else "pool-fallback")
                    route = {"provider": p.name, "pool": pool, "model": model,
                             "fallback": (pi > 0 or mi > 0), "reason": reason}
                    if route["fallback"] and log:
                        notify(f"using fallback {p.name} / {model}")
                    return msg, route

        if structural_error is not None:
            # Every pool rejected the request itself. Waiting cannot help.
            break

        # ---- nothing worked this round. Wait and try again (forever).
        waits = [e[5] for e in log if e[3] in pm.health.TRANSIENT and isinstance(e[5], (int, float)) and e[5] > 0]
        wait_s = min(waits) + 0.5 if waits else min(backoff, BACKOFF_MAX)
        wait_s = max(1.0, wait_s)

        if patience is not None:
            if wait_s > patience:
                raise LLMError("every key is busy", kind="busy")
            patience -= wait_s

        # Backend log gets the details. The UI gets a single soft line
        # via notify() at most once every SOFT_NOTIFY_INTERVAL seconds.
        logs.warn(f"chat_ex cycle {attempt_round}: all keys busy, "
                  f"waiting {int(wait_s)}s. Recent: "
                  + "; ".join(f"{e[2]}[{e[1]}]={e[3]}" for e in log[-3:]))
        # Always emit a short, human-readable status. The UI uses this to
        # show "Trying an alternative route…" in the live pill; the
        # terminal REPL prints it as a dim status line. If you need to
        # suppress the noise, lower the log level — do NOT gate this on
        # _LAST_SOFT_NOTIFY. Tests and the diagnostics panel rely on
        # seeing at least one notify per cycle.
        try:
            notify(f"waiting {int(wait_s)}s for an available key")
        except Exception:
            pass

        last_pool = log[-1][0] if log else "?"
        last_model = log[-1][1] if log else "?"
        progress(_progress_payload(last_pool, last_model,
                                   log[-1][2] if log else "?",
                                   log[-1][3] if log else "?", wait_s, log))

        slept = 0.0
        while slept < wait_s:
            if cancel is not None and cancel.is_set():
                raise LLMError("stopped by user", kind="stopped")
            time.sleep(min(0.5, wait_s - slept))
            slept += 0.5
            if int(slept * 2) % 6 == 0:
                progress({"title": f"Waiting {int(wait_s - slept)}s",
                          "detail": f"cycle {attempt_round}; checking keys again shortly",
                          "recent": [f"{e[2]} [{e[1]}] -> {e[3]}" for e in log[-4:]],
                          "route": f"{last_pool} · {last_model}"})

        # Grow the backoff for the next all-fail cycle.
        backoff = min(backoff * 1.6, BACKOFF_MAX)
        waited_notice = False

    # A structural error was set inside the loop — raise it now that we've
    # broken out. This is the ONLY place chat_ex raises for a structural
    # failure, so the loop (which calls chat_ex) sees it as a normal error.
    if structural_error is not None:
        try:
            from . import learning
            if task:
                for e in (log or [])[-1:]:
                    learning.observe_model(
                        e[0], e[1], False, 0, task=task
                    )
        except Exception:
            pass
        raise LLMError(structural_error, kind=structural_kind)


def _summary(log):
    if not log:
        return "No usable key. Check the Keys panel (or /providers)."
    groups = {}
    for pool, model, name, kind, reason, _ in log:
        g = groups.setdefault((pool, model), {})
        g.setdefault(kind, [0, reason])[0] += 1
    hints = {"auth": "replace the invalid keys (UI -> Keys, or /key NAME NEWKEY)",
             "quota": "daily quota is used up - it resets by itself (Google: midnight Pacific); meanwhile pick another model or add keys from other Google projects",
             "rate": "too many requests per minute - it frees up in about a minute",
             "model": "this model name is not available for that service - choose another one (UI -> model list, or /models)",
             "billing": "add credits / check billing for that service",
             "network": "could not reach the service - check your internet / VPN / base_url",
             "server": "the service is having problems - try again shortly",
             "empty": "the model returned an empty reply - try a different model or retry",
             "empty_param": "the model returned an empty or malformed reply - try a different model or retry"}
    lines = ["All keys/providers failed:"]
    seen = set()
    for (pool, model), kinds in groups.items():
        parts = [f"{n}x {k}" for k, (n, _) in kinds.items()]
        lines.append(f"  - {pool} / {model}: " + ", ".join(parts))
        for k, (_, reason) in kinds.items():
            if k not in seen and k in hints:
                seen.add(k)
                lines.append(f"      {k}: {hints[k]}.  e.g. {reason[:150]}")
    return "\n".join(lines)


def chat(cfg, messages, tools=None, notify=None, cancel=None, on_progress=None):
    return chat_ex(cfg, messages, tools, notify, cancel, on_progress)[0]


# ---------------------------------------------------------------- model listing
_MODEL_CACHE = {}


def _cache_put(key, value):
    if len(_MODEL_CACHE) > _MODEL_CACHE_MAX:
        for k in list(_MODEL_CACHE)[:16]:
            del _MODEL_CACHE[k]
    _MODEL_CACHE[key] = value


def _cache_key_for(p):
    return f"prov:{p.name}:{p.base_url}"


def _fetch_models_for(p, force=False):
    key = _cache_key_for(p)
    hit = _MODEL_CACHE.get(key)
    if hit and not force and time.time() - hit[0] < 600:
        return hit[1]
    d = _get_json(p.base_url + "/models", _headers(p))
    items = d.get("data") or d.get("models") or []
    ids = []
    for m in items:
        i = m.get("id") or m.get("name") if isinstance(m, dict) else m
        if isinstance(i, str):
            i = i[7:] if i.startswith("models/") else i
            if not re.search(r"embed|aqa|imagen|veo|tts|whisper|moderation|dall-e|image-gen",
                             i, re.I):
                ids.append(i)
    ids = sorted(set(ids))
    _cache_put(key, (time.time(), ids))
    return ids


def list_models(cfg, pool, force=False):
    pm = cfg.providers
    ps = pm.providers_in(pool)
    if not ps:
        raise LLMError(f"no such pool: {pool}")
    seen = set()
    last = None
    ordered = [p for p in ps if not pm.health.state(p, p.model)] + ps
    for p in ordered[:3]:
        try:
            ids = _fetch_models_for(p, force=force)
        except Exception as e:
            last = e
            continue
        for i in ids:
            seen.add(i)
        if seen:
            return sorted(seen)
    raise LLMError(f"could not list models for {pool}: {last}")


def model_listed(cfg, pool, model):
    try:
        return model in list_models(cfg, pool)
    except Exception:
        return None


def list_models_for_provider(p, force=False):
    try:
        return _fetch_models_for(p, force=force)
    except Exception as e:
        raise LLMError(f"could not list models for {p.name}: {e}")


def _verify_cache_key(final_answer, tool_results):
    h = hashlib.sha256()
    h.update(final_answer.encode("utf-8", "replace"))
    h.update(b"|")
    h.update(tool_results.encode("utf-8", "replace"))
    return h.hexdigest()


def _verify_cache_get(key):
    with _NO_TEMP_LOCK:
        return _VERIFY_CACHE.get(key)


def _verify_cache_put(key, claims):
    with _NO_TEMP_LOCK:
        if len(_VERIFY_CACHE) >= _VERIFY_CACHE_MAX:
            for k in list(_VERIFY_CACHE)[:16]:
                _VERIFY_CACHE.pop(k, None)
        _VERIFY_CACHE[key] = claims


def verify(cfg, messages, final_answer):
    """Strict-mode verifier. Returns [] on any failure."""
    if not final_answer or len(final_answer) < 80:
        return []
    trimmed = []
    turn_starts = []
    for i, m in enumerate(messages):
        if m.get("role") == "assistant":
            turn_starts.append(i)
    if len(turn_starts) >= 2:
        trimmed = messages[turn_starts[-2]:]
    else:
        trimmed = list(messages)

    tool_blob = "\n".join(
        str(m.get("content") or "") for m in trimmed if m.get("role") == "tool"
    )
    cache_key = _verify_cache_key(final_answer, tool_blob)
    cached = _verify_cache_get(cache_key)
    if cached is not None:
        return cached

    prompt = (
        "You are a strict fact-checker reviewing a draft answer against the conversation that "
        "produced it. For each factual claim the draft makes about the user's files, commands, "
        "system, or external facts, decide whether the conversation contains a TOOL CALL that "
        "actually verified it (a read_file, list_dir, run_shell, web_fetch, search_files, etc. "
        "whose result supports the claim). If a claim was NOT backed by an observed tool result, "
        "mark verified=false.\n\n"
        "Reply with ONLY a JSON object of this exact shape, no prose:\n"
        '{"claims":[{"claim":"...","verified":true,"note":"..."}]}\n\n'
        "If the draft contains no factual claims at all, reply {\"claims\":[]}.\n\n"
        "DRAFT ANSWER:\n" + final_answer
    )
    msgs = list(trimmed) + [{"role": "user", "content": prompt}]
    try:
        msg, _ = chat_ex(cfg, msgs, tools=None, patience=0, notify=lambda *_: None)
        txt = (msg.get("content") or "").strip()
        m = re.search(r"\{.*\}", txt, re.S)
        if not m:
            return []
        data = json.loads(m.group(0))
        claims = data.get("claims", [])
        result = [c for c in claims if isinstance(c, dict) and c.get("claim")]
        _verify_cache_put(cache_key, result)
        return result
    except Exception:
        return []