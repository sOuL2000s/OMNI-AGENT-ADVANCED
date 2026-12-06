# agent/gateway.py
"""Omni Gateway — the proxy half of "OmniRoute + Hermes in one box".

A local server that speaks the OpenAI API (and Anthropic's Messages API) and
routes every request through Omni's key-rotation / failover engine:

    your tool ──►  http://localhost:20128/v1  ──►  [ pools · keys · models ]
   (Cursor, Claude Code,                            rotate keys on 429/quota,
    Continue, Cline, SDKs,                          cool down bad keys, fall
    scripts, Omni's own agent)                      back across models/providers

Highlights
  * /v1/chat/completions   streaming and non-streaming, tools, JSON mode — the
                           request body is passed through untouched except for
                           the model name;
  * /v1/messages           Anthropic Messages API (tools + streaming) translated
                           to/from OpenAI, so Claude-style clients can use any
                           provider behind the gateway;
  * /v1/models, /v1/embeddings, /v1/usage, /health;
  * model names:  `auto` (all pools, in priority order) · `pool` · `pool/model`
                  · a *combo* you defined · a bare model id · aliases such as
                  `claude-*` → a combo of your choice;
  * combos: ordered target lists with a strategy (priority, round-robin,
            random, fastest);
  * failover happens before the first byte reaches the client, so a dead key is
    invisible; mid-stream failures are reported as an SSE error event;
  * optional gateway API keys (stored hashed); open on loopback by default;
  * browser-origin protection (a web page cannot spend your keys).

Default port 20128 — the same as OmniRoute, so existing configs keep working.
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import llm, logs, usage, translate

LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
AUTO_NAMES = {"", "auto", "omni", "omni/auto", "omniroute", "default", "best"}
STRATEGIES = ("priority", "round_robin", "random", "fastest")
# Errors caused by the request itself (not the key): another key will not help,
# but another *provider* might understand the request differently.
REQUEST_KINDS = {"tools", "fatal", "empty_param", "context", "param"}
MAX_BODY = 32 * 1024 * 1024


class GatewayError(Exception):
    def __init__(self, status, message, etype="api_error", retry_after=None):
        super().__init__(message)
        self.status, self.message, self.etype, self.retry_after = status, message, etype, retry_after


# ---------------------------------------------------------------- settings store
class Store:
    """data/gateway.json — combos, aliases and (hashed) gateway API keys."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data = {"combos": {}, "aliases": {}, "keys": [], "require_key": False}
        self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for k in self.data:
                    if k in raw:
                        self.data[k] = raw[k]
        except FileNotFoundError:
            pass
        except Exception as e:
            logs.warn(f"gateway: could not read {self.path.name}: {e}")

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)

    # ---- combos
    def set_combo(self, name, targets, strategy="priority"):
        name = (name or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,47}", name):
            raise ValueError("combo name: letters, digits, . _ - (max 48)")
        if name.lower() in AUTO_NAMES:
            raise ValueError(f"'{name}' is reserved")
        if strategy not in STRATEGIES:
            raise ValueError("strategy must be one of: " + ", ".join(STRATEGIES))
        if isinstance(targets, str):
            targets = re.split(r"[\s,]+", targets)
        targets = [t.strip() for t in targets if t and t.strip()]
        if not targets:
            raise ValueError("a combo needs at least one target (pool/model)")
        with self.lock:
            self.data["combos"][name] = {"strategy": strategy, "targets": targets}
            self.save()

    def delete_combo(self, name):
        with self.lock:
            self.data["combos"].pop(name, None)
            self.save()

    def set_alias(self, pattern, target):
        pattern = (pattern or "").strip()
        if not pattern:
            raise ValueError("alias pattern is empty")
        with self.lock:
            if target:
                self.data["aliases"][pattern] = target.strip()
            else:
                self.data["aliases"].pop(pattern, None)
            self.save()

    # ---- api keys (stored as SHA-256; the plaintext is shown once)
    @staticmethod
    def _hash(key):
        return hashlib.sha256(key.encode()).hexdigest()

    def create_key(self, name="key"):
        key = "omni-" + secrets.token_urlsafe(30)
        rec = {"id": secrets.token_hex(4), "name": (name or "key")[:40], "hash": self._hash(key),
               "prefix": key[:9], "created": int(time.time()), "last_used": 0}
        with self.lock:
            self.data["keys"].append(rec)
            self.save()
        return key, rec["id"]

    def delete_key(self, kid):
        with self.lock:
            self.data["keys"] = [k for k in self.data["keys"] if k["id"] != kid]
            self.save()

    def check_key(self, token):
        if not token:
            return False
        h = self._hash(token)
        with self.lock:
            for k in self.data["keys"]:
                if hmac.compare_digest(k["hash"], h):
                    k["last_used"] = int(time.time())
                    return True
        return False

    def public(self):
        with self.lock:
            return {"combos": dict(self.data["combos"]), "aliases": dict(self.data["aliases"]),
                    "require_key": bool(self.data.get("require_key")),
                    "keys": [{k: v for k, v in rec.items() if k != "hash"} for rec in self.data["keys"]]}


# ---------------------------------------------------------------- results
class JsonResult:
    def __init__(self, data, route):
        self.data, self.route = data, route


class StreamResult:
    def __init__(self, conn, first, gen, route):
        self.conn, self.first, self.gen, self.route = conn, first, gen, route

    def events(self):
        for e in self.first:
            yield e
        for e in self.gen:
            yield e

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------- router
class Router:
    def __init__(self, cfg, store: Store):
        self.cfg, self.store = cfg, store
        self.port = 0
        self._rr = {}
        self._rr_lock = threading.Lock()
        self.wait_budget = float(os.environ.get("AGENT_GATEWAY_WAIT", "25") or 25)

    # ---- model-name resolution -------------------------------------------
    def _is_self(self, p) -> bool:
        try:
            u = urllib.parse.urlparse(p.base_url)
            return bool(self.port) and u.port == self.port and (u.hostname or "") in LOOPBACK
        except Exception:
            return False

    def _pools(self):
        return [(n, [p for p in ps if not self._is_self(p)]) for n, ps in self.cfg.providers.pools()
                if any(not self._is_self(p) for p in ps)]

    def _discovered(self, pool):
        seen = []
        for p in self.cfg.providers.providers_in(pool):
            for m in p.models or []:
                if m not in seen:
                    seen.append(m)
        return seen

    def _single(self, name):
        """Resolve one non-combo name -> (targets, matched:bool)."""
        pm = self.cfg.providers
        names = [n for n, _ in self._pools()]
        m = (name or "").strip()
        if m.lower() in AUTO_NAMES:
            return [(n, None) for n in names], True
        if m in names:
            return [(m, None)], True
        if "/" in m:
            pool, _, rest = m.partition("/")
            if pool in names:
                # `openai/gpt-4o` can also be an OpenRouter id: prefer the
                # pool reading only when it is plausible.
                disc = self._discovered(pool)
                if not disc or rest in disc or rest.lower() in AUTO_NAMES or not any(m in self._discovered(n) for n in names):
                    return [(pool, None if rest.lower() in AUTO_NAMES else rest)], True
        hits = [(n, m) for n in names if m in self._discovered(n)]
        if hits:
            return hits, True
        hits = [(n, None) for n in names if pm.model_of(n) == m]
        if hits:
            return [(n, m) for n, _ in hits], True
        return [(n, None) for n in names], False

    def resolve(self, model):
        """-> (targets, explicit, how). `targets` = [(pool, model|None)]."""
        m = (model or "").strip()
        for pat, tgt in (self.store.data.get("aliases") or {}).items():
            if fnmatch.fnmatch(m.lower(), pat.lower()):
                m = tgt
                break
        combos = self.store.data.get("combos") or {}
        if m in combos:
            c = combos[m]
            targets = []
            for t in c.get("targets") or []:
                tt, ok = self._single(t)
                if ok:
                    targets += tt
            targets = self._dedupe(targets)
            return self._order(m, c.get("strategy", "priority"), targets), True, f"combo:{m}"
        targets, matched = self._single(m)
        if matched:
            return targets, m.lower() not in AUTO_NAMES, "auto" if m.lower() in AUTO_NAMES else m
        return targets, False, f"auto (unknown model '{m}')"

    @staticmethod
    def _dedupe(targets):
        seen, out = set(), []
        for t in targets:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

    def _order(self, name, strategy, targets):
        if len(targets) < 2 or strategy == "priority":
            return targets
        if strategy == "random":
            t = list(targets)
            random.shuffle(t)
            return t
        if strategy == "round_robin":
            with self._rr_lock:
                i = self._rr.get(name, 0) % len(targets)
                self._rr[name] = i + 1
            return targets[i:] + targets[:i]
        if strategy == "fastest":
            lat = {}
            for r in usage.snapshot(0)["rows"]:
                if r.get("ok"):
                    k = (r["pool"], r["model"])
                    lat.setdefault(k, []).append(r.get("avg_ms") or 10 ** 9)

            def score(t):
                pool, model = t
                model = model or self.cfg.providers.model_of(pool)
                v = lat.get((pool, model))
                return (sum(v) / len(v)) if v else 10 ** 8     # unknown = try after known-fast
            return sorted(targets, key=score)
        return targets

    # ---- one upstream attempt --------------------------------------------
    def _prepare(self, p, model, body, stream):
        send = dict(body, model=model)
        if stream:
            send["stream"] = True
        else:
            send.pop("stream", None)
            send.pop("stream_options", None)
        if send.get("tools") and "generativelanguage.googleapis.com" in p.base_url:
            send["tools"] = translate.gemini_safe_tools(send["tools"])
        return send

    def _attempt(self, p, model, body, path, stream):
        url = p.base_url + path
        headers = llm._headers(p)
        send = self._prepare(p, model, body, stream) if path.endswith("/completions") else dict(body, model=model)
        timeout = self.cfg.timeout
        t0 = time.time()
        if stream:
            try:
                conn, resp = llm.open_upstream(url, headers, send, timeout)
            except Exception as e:
                raise llm.Fail("network", f"network error: {e}", "pool_model", 15)
            status = resp.status
            rh = dict(resp.getheaders())
            ctype = (rh.get("Content-Type") or rh.get("content-type") or "").lower()
            if status != 200 or "event-stream" not in ctype:
                try:
                    text = resp.read().decode("utf-8", "replace")
                finally:
                    conn.close()
                return self._finish_json(p, model, status, rh, text, t0, stream_requested=True)
            gen = llm.iter_sse(resp)
            first = []
            try:
                while True:
                    ev = next(gen)
                    if ev == "[DONE]":
                        gen = iter(())
                        break
                    if isinstance(ev, dict) and ev.get("error") and not ev.get("choices"):
                        err = ev["error"]
                        code = err.get("code") if isinstance(err, dict) else None
                        conn.close()
                        raise llm.classify(code if isinstance(code, int) else 500, json.dumps(ev), rh)
                    first.append(ev)
                    # commit once the first chunk that carries something arrives
                    if (ev.get("choices") or ev.get("usage")):
                        break
            except StopIteration:
                gen = iter(())
            except llm.Fail:
                raise
            except Exception as e:
                conn.close()
                raise llm.Fail("network", f"stream failed before first byte: {e}", "pool_model", 15)
            return StreamResult(conn, first, gen, {"pool": p.pool, "key": p.name, "model": model,
                                                   "t0": t0, "provider": p})
        status, rh, text = llm._post_json_abortable(url, headers, send, timeout, None)
        return self._finish_json(p, model, status, rh, text, t0)

    def _finish_json(self, p, model, status, rh, text, t0, stream_requested=False):
        if status == 200:
            try:
                data = json.loads(text)
            except ValueError:
                raise llm.Fail("server", "upstream returned invalid JSON", "pool_model", 15)
            if isinstance(data, dict) and data.get("error") and not data.get("choices") and not data.get("data"):
                err = data["error"]
                code = err.get("code") if isinstance(err, dict) else None
                raise llm.classify(status, text, rh, effective_code=code if isinstance(code, int) else None)
            return JsonResult(data, {"pool": p.pool, "key": p.name, "model": model, "t0": t0,
                                     "provider": p, "ms": int((time.time() - t0) * 1000)})
        raise llm.classify(status, text, rh)

    # ---- the failover loop -------------------------------------------------
    def forward(self, body, targets, path="/chat/completions", stream=False):
        pm = self.cfg.providers
        if not targets:
            raise GatewayError(503, "No providers configured. Add API keys in the Omni UI (Keys & models).",
                               "no_providers")
        deadline = time.time() + self.wait_budget
        last_request_err = None
        rounds = 0
        while True:
            rounds += 1
            log = []
            skipped_pools = set()
            for pool, model in targets:
                chain = [model] if model else pm.model_chain(pool)
                for mdl in chain:
                    if not mdl or pool in skipped_pools:
                        continue
                    for p in pm.pick_order(pool, mdl):
                        if self._is_self(p):
                            continue
                        st = pm.health.state(p, mdl)
                        if st:
                            log.append((pool, mdl, p.name, st["kind"], st["remaining"]))
                            if st["scope"] == "pool_model":
                                break
                            continue
                        try:
                            res = self._attempt(p, mdl, body, path, stream)
                        except llm.Fail as f:
                            if f.msg == "stopped by user":
                                raise GatewayError(499, "client closed request", "cancelled")
                            usage.record(pool, p.name, mdl, False, 0, kind=f.kind, note=f.msg,
                                         source="gateway")
                            logs.warn(f"gateway: {p.name} [{mdl}] {f.kind}: {f.msg[:160]}")
                            if f.kind in REQUEST_KINDS:
                                last_request_err = f
                                skipped_pools.add(pool)
                                break
                            pm.health.mark(p, mdl, f.scope, f.kind, f.cooldown, f.msg)
                            log.append((pool, mdl, p.name, f.kind, f.cooldown))
                            if f.scope == "pool_model":
                                break
                            continue
                        pm.health.ok(p)
                        pm.note_used(pool, p.name)
                        res.route["fallback"] = bool(log)
                        return res
            # ---- nothing worked this round
            if last_request_err is not None and not any(
                    k in ("rate", "quota", "server", "network") for _, _, _, k, _ in log):
                f = last_request_err
                raise GatewayError(f.status if f.status in (400, 413, 422) else 400,
                                   f.msg, "invalid_request_error")
            waits = [r for _, _, _, k, r in log if k in ("rate", "server", "network")
                     and isinstance(r, (int, float)) and r > 0]
            if waits and time.time() + min(waits) < deadline:
                time.sleep(min(max(min(waits), 1.0), 10.0))
                continue
            raise self._final_error(log)

    @staticmethod
    def _final_error(log):
        kinds = {k for _, _, _, k, _ in log}
        summary = "; ".join(f"{p}/{m}: {k}" for p, m, _, k, _ in log[:6]) or "no usable key"
        if kinds & {"rate", "quota"}:
            waits = [r for _, _, _, k, r in log if k in ("rate", "quota") and isinstance(r, (int, float))]
            return GatewayError(429, f"All keys are rate-limited or out of quota ({summary}).",
                                "rate_limit_error", retry_after=int(min(waits)) if waits else 30)
        if kinds and kinds <= {"auth", "billing"}:
            return GatewayError(502, f"Every upstream key is invalid or has no credit ({summary}).",
                                "authentication_error")
        return GatewayError(503, f"All upstream providers failed ({summary}).", "api_error",
                            retry_after=15)

    # ---- /v1/models ---------------------------------------------------------
    def model_list(self):
        pm = self.cfg.providers
        out = [{"id": "auto", "object": "model", "created": 0, "owned_by": "omni"}]
        for c in (self.store.data.get("combos") or {}):
            out.append({"id": c, "object": "model", "created": 0, "owned_by": "omni-combo"})
        seen = {"auto"} | set(self.store.data.get("combos") or {})
        for pool, _ in self._pools():
            cand = [pm.model_of(pool)] + pm.fallbacks(pool) + self._discovered(pool)
            for m in cand:
                if not m:
                    continue
                mid = f"{pool}/{m}"
                if mid not in seen and len(out) < 1500:
                    seen.add(mid)
                    out.append({"id": mid, "object": "model", "created": 0, "owned_by": pool})
        return out


# ---------------------------------------------------------------- token helpers
def _est_tokens(obj) -> int:
    try:
        return max(1, len(json.dumps(obj, ensure_ascii=False)) // 4)
    except Exception:
        return 1


def _sse_chunk(obj) -> bytes:
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def _json_to_chunks(data: dict):
    """Turn a full completion into SSE chunks (upstream ignored stream=true)."""
    choice = (data.get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    delta = {"role": "assistant"}
    if msg.get("content"):
        delta["content"] = msg["content"]
    if msg.get("tool_calls"):
        delta["tool_calls"] = [dict(tc, index=i) for i, tc in enumerate(msg["tool_calls"])]
    base = {"id": data.get("id") or translate.new_id(), "object": "chat.completion.chunk",
            "created": data.get("created") or translate.now(), "model": data.get("model", "")}
    yield dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}])
    last = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason") or "stop"}])
    if data.get("usage"):
        last["usage"] = data["usage"]
    yield last


# ---------------------------------------------------------------- HTTP server
def make_handler(gw: "Gateway"):
    class H(BaseHTTPRequestHandler):
        server_version = "OmniGateway/3.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        # ---- plumbing
        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            try:
                host = urllib.parse.urlparse(origin).hostname or ""
            except Exception:
                return False
            return host in LOOPBACK or host in gw.extra_origins

        def _cors(self):
            o = self.headers.get("Origin")
            if o and self._origin_ok():
                return [("Access-Control-Allow-Origin", o), ("Vary", "Origin"),
                        ("Access-Control-Allow-Headers", "authorization, content-type, x-api-key, anthropic-version"),
                        ("Access-Control-Allow-Methods", "GET, POST, OPTIONS")]
            return []

        def _send(self, code, obj, extra=(), ctype="application/json"):
            body = obj if isinstance(obj, (bytes, bytearray)) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in list(extra) + self._cors():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _error(self, err: GatewayError, anthropic=False):
            extra = []
            if err.retry_after:
                extra.append(("Retry-After", str(int(err.retry_after))))
            if anthropic:
                etype = {429: "rate_limit_error", 401: "authentication_error", 400: "invalid_request_error"}.get(err.status, "api_error")
                payload = {"type": "error", "error": {"type": etype, "message": err.message}}
            else:
                payload = {"error": {"message": err.message, "type": err.etype, "code": err.status}}
            self.close_connection = True
            self._send(err.status, payload, extra)

        def _token(self):
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            return (self.headers.get("x-api-key") or "").strip()

        def _auth(self):
            required = gw.store.data.get("require_key") or bool(gw.store.data.get("keys")) or gw.require_key_env
            if not required:
                return True
            tok = self._token()
            if gw.master_key and hmac.compare_digest(tok.encode(), gw.master_key.encode()):
                return True
            return gw.store.check_key(tok)

        def _body_json(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise GatewayError(413, "request body too large", "invalid_request_error")
            raw = self.rfile.read(n) if n else b"{}"
            try:
                data = json.loads(raw.decode("utf-8-sig") or "{}")
            except ValueError:
                raise GatewayError(400, "request body is not valid JSON", "invalid_request_error")
            if not isinstance(data, dict):
                raise GatewayError(400, "request body must be a JSON object", "invalid_request_error")
            return data

        # ---- dispatch
        def do_OPTIONS(self):
            if not self._origin_ok():
                return self._send(403, {"error": {"message": "origin not allowed"}})
            self._send(204, b"")

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def _route(self, method):
            path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
            anth = path.startswith("/v1/messages")
            try:
                if not self._origin_ok():
                    raise GatewayError(403, "browser origin not allowed", "permission_error")
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
                if gw.loopback_only and host and host not in LOOPBACK and host not in gw.extra_origins:
                    raise GatewayError(403, "bad Host header", "permission_error")
                if path in ("/", "/health", "/healthz", "/v1/health") and method == "GET":
                    return self._send(200, gw.health())
                if not self._auth():
                    raise GatewayError(401, "invalid or missing gateway API key", "authentication_error")
                if method == "GET":
                    if path in ("/v1/models", "/models"):
                        return self._send(200, {"object": "list", "data": gw.router.model_list()})
                    if path.startswith("/v1/models/"):
                        mid = urllib.parse.unquote(path[len("/v1/models/"):])
                        for m in gw.router.model_list():
                            if m["id"] == mid:
                                return self._send(200, m)
                        raise GatewayError(404, f"model '{mid}' not found", "not_found_error")
                    if path == "/v1/usage":
                        snap = usage.snapshot(100)
                        snap["pools"] = gw.cfg.providers.summary()
                        for pl in snap["pools"]:
                            for k in pl["keys"]:
                                k.pop("models", None)
                        return self._send(200, snap)
                    raise GatewayError(404, "not found", "not_found_error")
                # ---- POST
                if path in ("/v1/chat/completions", "/chat/completions"):
                    return gw.chat(self, self._body_json())
                if path == "/v1/messages":
                    return gw.messages(self, self._body_json())
                if path == "/v1/messages/count_tokens":
                    b = self._body_json()
                    return self._send(200, {"input_tokens": _est_tokens([b.get("system"), b.get("messages"), b.get("tools")])})
                if path in ("/v1/embeddings", "/embeddings"):
                    return gw.embeddings(self, self._body_json())
                raise GatewayError(404, "not found", "not_found_error")
            except GatewayError as e:
                self._error(e, anthropic=anth)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception as e:
                logs.error(f"gateway: unhandled {type(e).__name__}: {e}")
                try:
                    self._error(GatewayError(500, f"internal error: {type(e).__name__}"), anthropic=anth)
                except Exception:
                    pass

    return H


class Gateway:
    def __init__(self, cfg, host="127.0.0.1", port=None):
        self.cfg = cfg
        self.host = host
        self.port = int(port or getattr(cfg, "gateway_port", 20128) or 20128)
        self.store = Store(Path(cfg.data_dir) / "gateway.json")
        self.router = Router(cfg, self.store)
        self.loopback_only = host in LOOPBACK
        self.extra_origins = {h.strip().lower() for h in os.environ.get("AGENT_GATEWAY_ORIGINS", "").split(",") if h.strip()}
        self.master_key = os.environ.get("AGENT_GATEWAY_KEY", "").strip()
        self.require_key_env = bool(self.master_key)
        self.srv = None
        self.thread = None
        self.started_at = 0.0

    # ---- lifecycle
    def start(self):
        if self.srv:
            return self.port
        last = None
        for p in range(self.port, self.port + 20):
            try:
                self.srv = ThreadingHTTPServer((self.host, p), make_handler(self))
                self.port = self.srv.server_address[1]
                break
            except OSError as e:
                last = e
        if not self.srv:
            raise OSError(f"gateway: no free port near {self.port}: {last}")
        self.srv.daemon_threads = True
        self.router.port = self.port
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True, name="omni-gateway")
        self.thread.start()
        self.started_at = time.time()
        if not self.loopback_only and not (self.store.data.get("keys") or self.master_key):
            logs.warn("gateway: listening beyond this computer WITHOUT an API key — create one in the Gateway panel")
        logs.notice(f"gateway: listening on http://{self.host}:{self.port}/v1")
        return self.port

    def stop(self):
        if self.srv:
            try:
                self.srv.shutdown()
                self.srv.server_close()
            except Exception:
                pass
            self.srv = None

    @property
    def url(self):
        return f"http://{'localhost' if self.loopback_only else self.host}:{self.port}/v1"

    def health(self):
        pools = self.cfg.providers.summary()
        ready = sum(p["counts"]["ready"] for p in pools)
        return {"ok": True, "name": "omni-gateway", "version": "3.0", "pools": len(pools),
                "keys_ready": ready, "uptime": int(time.time() - self.started_at) if self.started_at else 0}

    def status(self):
        s = self.store.public()
        s.update({"running": bool(self.srv), "url": self.url, "port": self.port, "host": self.host,
                  "master_key_set": bool(self.master_key), "strategies": list(STRATEGIES)})
        return s

    # ---- endpoints ----------------------------------------------------------
    def _resolve(self, body, force_auto_if_unknown=True):
        targets, explicit, how = self.router.resolve(body.get("model"))
        return targets, how

    def chat(self, h, body):
        if not isinstance(body.get("messages"), list) or not body["messages"]:
            raise GatewayError(400, "`messages` must be a non-empty array", "invalid_request_error")
        targets, how = self._resolve(body)
        stream = bool(body.get("stream"))
        usage.set_source("gateway")
        try:
            res = self.router.forward(body, targets, "/chat/completions", stream)
        finally:
            usage.set_source(None)
        route = res.route
        hdrs = [("X-Omni-Pool", route["pool"]), ("X-Omni-Model", str(route["model"])),
                ("X-Omni-Route", how)]
        if isinstance(res, JsonResult):
            data = res.data
            self._record(route, data.get("usage"), True, body, data)
            if stream:
                return self._stream_chunks(h, route, hdrs, _json_to_chunks(data), body, None)
            return h._send(200, data, hdrs)
        return self._stream_chunks(h, route, hdrs, res.events(), body, res)

    def _record(self, route, usage_d, ok, body, data=None, text_chars=0, kind=""):
        ms = int((time.time() - route.get("t0", time.time())) * 1000)
        u = dict(usage_d or {})
        if not u:
            u = {"prompt_tokens": _est_tokens(body.get("messages")),
                 "completion_tokens": max(1, (text_chars or len(json.dumps((data or {}).get("choices", ""))) ) // 4)}
        usage.record(route["pool"], route["key"], route["model"], ok, ms, u, kind=kind, source="gateway")

    def _stream_chunks(self, h, route, hdrs, events, body, res):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-cache")
        h.send_header("Connection", "close")
        h.send_header("X-Accel-Buffering", "no")
        for k, v in hdrs + h._cors():
            h.send_header(k, v)
        h.end_headers()
        h.close_connection = True
        chars, usage_d, ok, err = 0, None, True, ""
        try:
            for ev in events:
                if isinstance(ev, dict):
                    if ev.get("usage"):
                        usage_d = ev["usage"]
                    for ch in ev.get("choices") or []:
                        chars += len((ch.get("delta") or {}).get("content") or "")
                h.wfile.write(_sse_chunk(ev))
                h.wfile.flush()
            h.wfile.write(b"data: [DONE]\n\n")
            h.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            ok, err = False, "client disconnected"
        except Exception as e:
            ok, err = False, f"{type(e).__name__}: {e}"
            self.cfg.providers.health.mark(route["provider"], route["model"], "key_model", "network", 15, err)
            try:
                h.wfile.write(_sse_chunk({"error": {"message": f"upstream stream failed: {err}", "type": "api_error"}}))
                h.wfile.write(b"data: [DONE]\n\n")
                h.wfile.flush()
            except Exception:
                pass
        finally:
            if res is not None:
                res.close()
            self._record(route, usage_d, ok or err == "client disconnected", body,
                         text_chars=chars, kind="" if ok else "stream")

    def messages(self, h, req):
        if not isinstance(req.get("messages"), list):
            raise GatewayError(400, "`messages` must be an array", "invalid_request_error")
        body = translate.anthropic_to_openai(req)
        targets, how = self._resolve(body)
        stream = bool(req.get("stream"))
        model_name = req.get("model") or "omni"
        usage.set_source("gateway")
        try:
            res = self.router.forward(body, targets, "/chat/completions", stream)
        finally:
            usage.set_source(None)
        route = res.route
        hdrs = [("X-Omni-Pool", route["pool"]), ("X-Omni-Model", str(route["model"])), ("X-Omni-Route", how)]
        if isinstance(res, JsonResult) and not stream:
            self._record(route, res.data.get("usage"), True, body, res.data)
            return h._send(200, translate.openai_to_anthropic(res.data, model_name), hdrs)
        events = _json_to_chunks(res.data) if isinstance(res, JsonResult) else res.events()
        if isinstance(res, JsonResult):
            self._record(route, res.data.get("usage"), True, body, res.data)
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-cache")
        h.send_header("Connection", "close")
        for k, v in hdrs + h._cors():
            h.send_header(k, v)
        h.end_headers()
        h.close_connection = True
        conv = translate.AnthropicStream(model_name, _est_tokens(body.get("messages")))
        ok, usage_d, chars = True, None, 0
        try:
            for ev in events:
                if isinstance(ev, dict):
                    if ev.get("usage"):
                        usage_d = ev["usage"]
                    for ch in ev.get("choices") or []:
                        chars += len((ch.get("delta") or {}).get("content") or "")
                    for blob in conv.feed(ev):
                        h.wfile.write(blob)
                    h.wfile.flush()
            for blob in conv.finish():
                h.wfile.write(blob)
            h.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            ok = False
        except Exception as e:
            ok = False
            try:
                for blob in conv.error(f"upstream stream failed: {e}"):
                    h.wfile.write(blob)
                h.wfile.flush()
            except Exception:
                pass
        finally:
            if isinstance(res, StreamResult):
                res.close()
                self._record(route, usage_d, ok, body, text_chars=chars, kind="" if ok else "stream")

    def embeddings(self, h, body):
        targets, how = self._resolve(body)
        usage.set_source("gateway")
        try:
            res = self.router.forward(body, targets, "/embeddings", False)
        finally:
            usage.set_source(None)
        route = res.route
        self._record(route, res.data.get("usage"), True, {"messages": body.get("input")}, res.data)
        return h._send(200, res.data, [("X-Omni-Pool", route["pool"]), ("X-Omni-Model", str(route["model"]))])


_GATEWAY = {"gw": None}


def get(cfg, host=None, port=None) -> Gateway:
    gw = _GATEWAY["gw"]
    if gw is None:
        gw = _GATEWAY["gw"] = Gateway(cfg, host or os.environ.get("AGENT_GATEWAY_HOST", "127.0.0.1"), port)
    return gw


def start_background(cfg, host=None, port=None):
    """Start the gateway in this process (used by `omni ui`). Never raises."""
    if os.environ.get("AGENT_GATEWAY", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    try:
        gw = get(cfg, host, port)
        gw.start()
        return gw
    except Exception as e:
        logs.warn(f"gateway: could not start: {e}")
        return None
