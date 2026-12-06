"""Gateway tests: a real Omni gateway in front of mock upstream providers."""
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_failover import make_cfg                      # noqa: E402
from agent import gateway, llm, usage                   # noqa: E402


class Upstream:
    """handler(call) -> (status, obj) for JSON, or (200, ["text", ...]) / (200, {"stream": [events]}) for SSE."""

    def __init__(self, handler):
        self.calls, self.handler = [], handler
        up = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, code, obj, extra=()):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self._json(200, {"data": [{"id": "m1"}, {"id": "m2"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                call = {"key": (self.headers.get("Authorization") or "").replace("Bearer ", ""),
                        "model": body.get("model"), "body": body, "path": self.path}
                up.calls.append(call)
                status, out = up.handler(call)
                if isinstance(out, dict) and "stream" in out:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for ev in out["stream"]:
                        self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
                self._json(status, out)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/v1"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def completion(text="hi", tool_calls=None):
    msg = {"role": "assistant", "content": text}
    if tool_calls:
        msg = {"role": "assistant", "content": None, "tool_calls": tool_calls}
    return {"id": "x", "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3}}


def chunks(*parts, finish="stop"):
    ev = [{"id": "c", "choices": [{"index": 0, "delta": {"content": p}}]} for p in parts]
    ev.append({"id": "c", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
               "usage": {"prompt_tokens": 9, "completion_tokens": 2}})
    return ev


class GW(unittest.TestCase):
    def setUp(self):
        llm.MIN_RATE_COOLDOWN = 1
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.ups = []
        usage.reset()
        self.gw = gateway.Gateway(self.cfg, "127.0.0.1", 0)
        self.gw.router.wait_budget = 3
        self.gw.start()

    def tearDown(self):
        self.gw.stop()
        for u in self.ups:
            u.close()
        import gc
        gc.collect()
        self.tmp.cleanup()

    def upstream(self, handler, pool, keys=("k1",), model="m1", **kw):
        u = Upstream(handler)
        self.ups.append(u)
        self.cfg.providers.add_keys(pool, list(keys), u.url, model)
        return u

    def req(self, method, path, body=None, headers=None, raw=False):
        c = http.client.HTTPConnection("127.0.0.1", self.gw.port, timeout=20)
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        hdrs = dict(r.getheaders())
        c.close()
        if raw:
            return r.status, hdrs, data
        try:
            return r.status, hdrs, json.loads(data)
        except ValueError:
            return r.status, hdrs, data

    CHAT = {"model": "auto", "messages": [{"role": "user", "content": "hello"}]}

    # ------------------------------------------------------------ basics
    def test_health_and_models(self):
        self.upstream(lambda c: (200, completion()), "alpha")
        st, _, d = self.req("GET", "/health")
        self.assertTrue(d["ok"])
        self.gw.store.set_combo("fast", ["alpha/m1"])
        st, _, d = self.req("GET", "/v1/models")
        ids = [m["id"] for m in d["data"]]
        self.assertIn("auto", ids)
        self.assertIn("fast", ids)
        self.assertIn("alpha/m1", ids)

    def test_chat_passthrough_keeps_fields_and_replaces_model(self):
        u = self.upstream(lambda c: (200, completion("pong")), "alpha")
        body = dict(self.CHAT, model="alpha/m1", max_tokens=33, response_format={"type": "json_object"},
                    tools=[{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}])
        st, h, d = self.req("POST", "/v1/chat/completions", body)
        self.assertEqual(st, 200)
        self.assertEqual(d["choices"][0]["message"]["content"], "pong")
        sent = u.calls[0]["body"]
        self.assertEqual(sent["model"], "m1")
        self.assertEqual(sent["max_tokens"], 33)
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(h["X-Omni-Pool"], "alpha")

    def test_rotates_past_rate_limited_key(self):
        def handler(c):
            if c["key"] == "bad":
                return 429, {"error": {"message": "slow down", "code": 429}}
            return 200, completion("from-good")
        self.upstream(handler, "alpha", keys=("bad", "good"))
        for _ in range(3):
            st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT)
            self.assertEqual(st, 200)
            self.assertEqual(d["choices"][0]["message"]["content"], "from-good")
        snap = usage.snapshot()
        self.assertGreaterEqual(snap["totals"]["ok"], 3)

    def test_fails_over_to_second_pool(self):
        self.upstream(lambda c: (401, {"error": {"message": "invalid api key"}}), "alpha")
        self.upstream(lambda c: (200, completion("beta-here")), "beta")
        st, h, d = self.req("POST", "/v1/chat/completions", self.CHAT)
        self.assertEqual(st, 200)
        self.assertEqual(d["choices"][0]["message"]["content"], "beta-here")
        self.assertEqual(h["X-Omni-Pool"], "beta")

    def test_all_rate_limited_returns_429_with_retry_after(self):
        self.upstream(lambda c: (429, {"error": {"message": "per day quota", "code": 429}}), "alpha")
        self.gw.router.wait_budget = 0
        st, h, d = self.req("POST", "/v1/chat/completions", self.CHAT)
        self.assertEqual(st, 429)
        self.assertIn("Retry-After", h)
        self.assertEqual(d["error"]["type"], "rate_limit_error")

    def test_no_providers_is_503_not_a_crash(self):
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT)
        self.assertEqual(st, 503)

    def test_request_error_is_returned_not_retried_forever(self):
        self.upstream(lambda c: (400, {"error": {"message": "maximum context length is 8192 tokens"}}), "alpha")
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT)
        self.assertEqual(st, 400)
        self.assertIn("context", d["error"]["message"].lower())

    def test_bad_input(self):
        st, _, d = self.req("POST", "/v1/chat/completions", {"model": "auto"})
        self.assertEqual(st, 400)
        c = http.client.HTTPConnection("127.0.0.1", self.gw.port)
        c.request("POST", "/v1/chat/completions", body="{nope", headers={"Content-Type": "application/json"})
        self.assertEqual(c.getresponse().status, 400)

    # ------------------------------------------------------------ streaming
    def test_streaming_passthrough(self):
        u = self.upstream(lambda c: (200, {"stream": chunks("Hel", "lo")}), "alpha")
        st, h, raw = self.req("POST", "/v1/chat/completions", dict(self.CHAT, stream=True), raw=True)
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", h["Content-Type"])
        text = raw.decode()
        self.assertIn('"Hel"', text)
        self.assertTrue(text.rstrip().endswith("[DONE]"))
        self.assertTrue(u.calls[0]["body"]["stream"])

    def test_stream_fails_over_before_first_byte(self):
        def handler(c):
            if c["key"] == "bad":
                return 429, {"error": {"message": "rate limit", "code": 429}}
            return 200, {"stream": chunks("ok")}
        self.upstream(handler, "alpha", keys=("bad", "good"))
        st, _, raw = self.req("POST", "/v1/chat/completions", dict(self.CHAT, stream=True), raw=True)
        self.assertEqual(st, 200)
        self.assertIn('"ok"', raw.decode())

    def test_stream_requested_but_upstream_returns_json(self):
        self.upstream(lambda c: (200, completion("whole")), "alpha")
        st, _, raw = self.req("POST", "/v1/chat/completions", dict(self.CHAT, stream=True), raw=True)
        self.assertEqual(st, 200)
        self.assertIn("whole", raw.decode())
        self.assertIn("[DONE]", raw.decode())

    # ------------------------------------------------------------ combos / aliases
    def test_combo_priority_and_alias(self):
        a = self.upstream(lambda c: (200, completion("A")), "alpha")
        b = self.upstream(lambda c: (200, completion("B")), "beta")
        self.gw.store.set_combo("prefer-beta", ["beta/m1", "alpha/m1"])
        st, _, d = self.req("POST", "/v1/chat/completions", dict(self.CHAT, model="prefer-beta"))
        self.assertEqual(d["choices"][0]["message"]["content"], "B")
        self.gw.store.set_alias("claude-*", "prefer-beta")
        st, _, d = self.req("POST", "/v1/chat/completions", dict(self.CHAT, model="claude-sonnet-4-5"))
        self.assertEqual(d["choices"][0]["message"]["content"], "B")
        self.assertEqual(len(a.calls), 0)

    def test_combo_round_robin(self):
        self.upstream(lambda c: (200, completion("A")), "alpha")
        self.upstream(lambda c: (200, completion("B")), "beta")
        self.gw.store.set_combo("rr", ["alpha/m1", "beta/m1"], "round_robin")
        got = [self.req("POST", "/v1/chat/completions", dict(self.CHAT, model="rr"))[2]["choices"][0]["message"]["content"]
               for _ in range(4)]
        self.assertEqual(sorted(set(got)), ["A", "B"])

    def test_unknown_model_falls_back_to_auto(self):
        self.upstream(lambda c: (200, completion("ok")), "alpha")
        st, h, d = self.req("POST", "/v1/chat/completions", dict(self.CHAT, model="gpt-4o-2099"))
        self.assertEqual(st, 200)
        self.assertIn("unknown", h["X-Omni-Route"])

    def test_pool_pointing_at_the_gateway_itself_is_skipped(self):
        self.cfg.providers.add_keys("selfpool", ["k"], f"http://127.0.0.1:{self.gw.port}/v1", "m")
        self.upstream(lambda c: (200, completion("real")), "alpha")
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT)
        self.assertEqual(st, 200)
        self.assertEqual(d["choices"][0]["message"]["content"], "real")

    # ------------------------------------------------------------ security
    def test_api_keys_required_once_one_exists(self):
        self.upstream(lambda c: (200, completion()), "alpha")
        key, _ = self.gw.store.create_key("test")
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT)
        self.assertEqual(st, 401)
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT, {"Authorization": "Bearer nope"})
        self.assertEqual(st, 401)
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT, {"Authorization": f"Bearer {key}"})
        self.assertEqual(st, 200)
        st, _, d = self.req("POST", "/v1/chat/completions", self.CHAT, {"x-api-key": key})
        self.assertEqual(st, 200)
        st, _, _ = self.req("GET", "/health")
        self.assertEqual(st, 200)
        raw = (Path(self.tmp.name) / "gateway.json").read_text()
        self.assertNotIn(key, raw, "gateway keys must be stored hashed")

    def test_foreign_browser_origin_is_rejected(self):
        self.upstream(lambda c: (200, completion()), "alpha")
        st, _, _ = self.req("POST", "/v1/chat/completions", self.CHAT, {"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _, _ = self.req("POST", "/v1/chat/completions", self.CHAT, {"Origin": "http://localhost:3000"})
        self.assertEqual(st, 200)

    # ------------------------------------------------------------ anthropic
    def test_anthropic_messages_roundtrip_with_tools(self):
        seen = {}

        def handler(c):
            seen["body"] = c["body"]
            return 200, completion(tool_calls=[{"id": "call_1", "type": "function",
                                                "function": {"name": "get_weather", "arguments": json.dumps({"city": "Pune"})}}])
        self.upstream(handler, "alpha")
        req = {"model": "claude-sonnet-4-5", "max_tokens": 100, "system": "be brief",
               "messages": [{"role": "user", "content": [{"type": "text", "text": "weather?"}]},
                            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "X"}}]},
                            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "sunny"}]}],
               "tools": [{"name": "get_weather", "description": "d", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}],
               "tool_choice": {"type": "any"}}
        st, h, d = self.req("POST", "/v1/messages", req)
        self.assertEqual(st, 200, d)
        self.assertEqual(d["type"], "message")
        self.assertEqual(d["stop_reason"], "tool_use")
        tu = [b for b in d["content"] if b["type"] == "tool_use"][0]
        self.assertEqual(tu["input"], {"city": "Pune"})
        self.assertEqual(d["usage"]["input_tokens"], 5)
        m = seen["body"]["messages"]
        self.assertEqual(m[0], {"role": "system", "content": "be brief"})
        self.assertEqual([x["role"] for x in m], ["system", "user", "assistant", "tool"])
        self.assertEqual(m[3]["tool_call_id"], "toolu_1")
        self.assertEqual(seen["body"]["tool_choice"], "required")
        self.assertEqual(seen["body"]["tools"][0]["function"]["name"], "get_weather")

    def test_anthropic_streaming(self):
        self.upstream(lambda c: (200, {"stream": chunks("Hel", "lo")}), "alpha")
        req = {"model": "claude-x", "max_tokens": 50, "stream": True, "messages": [{"role": "user", "content": "hi"}]}
        st, h, raw = self.req("POST", "/v1/messages", req, raw=True)
        self.assertEqual(st, 200)
        text = raw.decode()
        order = [l[7:] for l in text.splitlines() if l.startswith("event: ")]
        self.assertEqual(order[0], "message_start")
        self.assertIn("content_block_delta", order)
        self.assertEqual(order[-2:], ["message_delta", "message_stop"])
        self.assertIn('"text": "Hel"', text)

    def test_anthropic_error_shape(self):
        st, _, d = self.req("POST", "/v1/messages", {"model": "x", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(st, 503)
        self.assertEqual(d["type"], "error")

    def test_gemini_upstream_gets_clean_tool_schemas(self):
        u = Upstream(lambda c: (200, completion()))
        self.ups.append(u)
        url = u.url.replace("127.0.0.1", "127.0.0.1")
        self.cfg.providers.add_keys("gem", ["k"], url, "m1")
        p = self.cfg.providers.providers_in("gem")[0]
        p.base_url = url   # (kept local; the Gemini rewrite keys on the real host name)
        from agent import translate
        t = translate.gemini_safe_tools([{"type": "function", "function": {"name": "f", "parameters": {
            "type": "object", "additionalProperties": False, "$schema": "x",
            "properties": {"a": {"anyOf": [{"type": "string"}, {"type": "null"}]}, "b": {"type": ["integer", "null"]}}}}}])
        props = t[0]["function"]["parameters"]["properties"]
        self.assertEqual(props["a"]["type"], "string")
        self.assertEqual(props["b"]["type"], "integer")
        self.assertNotIn("additionalProperties", t[0]["function"]["parameters"])

    def test_embeddings_and_usage_endpoint(self):
        u = self.upstream(lambda c: (200, {"data": [{"embedding": [0.1, 0.2]}], "usage": {"prompt_tokens": 2}}), "alpha")
        st, _, d = self.req("POST", "/v1/embeddings", {"model": "auto", "input": "x"})
        self.assertEqual(st, 200)
        self.assertEqual(u.calls[0]["path"], "/v1/embeddings")
        st, _, d = self.req("GET", "/v1/usage")
        self.assertEqual(st, 200)
        self.assertIn("totals", d)
        self.assertNotIn("api_key", json.dumps(d))


if __name__ == "__main__":
    unittest.main()
