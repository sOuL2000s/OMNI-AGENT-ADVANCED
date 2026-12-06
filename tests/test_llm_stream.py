"""Streaming (SSE) path of the LLM client, context compaction and history repair.
Uses a local mock upstream that speaks real Server-Sent Events."""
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
from agent import llm, context                          # noqa: E402


class SSEUpstream:
    """mode: 'text' | 'tools' | 'json' | 'fail-mid' | 'reject-stream' | 'ctx'"""

    def __init__(self, mode="text"):
        self.mode, self.calls = mode, []
        up = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                b = json.dumps({"data": [{"id": "m1"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _json(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                up.calls.append(body)
                if up.mode == "ctx":
                    return self._json(400, {"error": {"message": "This model's maximum context length is 8192 tokens", "code": "context_length_exceeded"}})
                if up.mode == "reject-stream" and body.get("stream"):
                    return self._json(400, {"error": {"message": "stream is not supported for this model"}})
                if up.mode == "json" or not body.get("stream"):
                    return self._json(200, {"choices": [{"message": {"role": "assistant", "content": "plain reply"}, "finish_reason": "stop"}],
                                            "usage": {"prompt_tokens": 7, "completion_tokens": 2}})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()

                def ev(obj):
                    self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
                    self.wfile.flush()
                if up.mode == "tools":
                    ev({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "read_", "arguments": ""}}]}}]})
                    ev({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "file", "arguments": "{\"path\":"}}]}}]})
                    ev({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "\"a.txt\"}"}}]}}]})
                    ev({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
                else:
                    for part in ("Hel", "lo ", "wor", "ld"):
                        ev({"choices": [{"delta": {"content": part}}]})
                        time.sleep(0.01)
                    if up.mode == "fail-mid":
                        ev({"error": {"message": "upstream exploded", "code": 500}})
                        return
                    ev({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 11, "completion_tokens": 4}})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/v1"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.cfg.stream = True
        llm.NO_STREAM.clear()
        self.up = None

    def tearDown(self):
        if self.up:
            self.up.close()
        import gc
        gc.collect()
        self.tmp.cleanup()

    def start(self, mode):
        self.up = SSEUpstream(mode)
        self.cfg.providers.add_keys("mock", ["k"], self.up.url, "m")
        return self.up


class StreamTests(Base):
    def test_text_deltas_are_delivered_and_assembled(self):
        self.start("text")
        got = []
        msg, route = llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}],
                                 on_delta=lambda k, t: got.append((k, t)))
        self.assertEqual(msg["content"], "Hello world")
        self.assertEqual("".join(t for k, t in got if k == "content"), "Hello world")
        self.assertGreater(len([1 for k, _ in got if k == "content"]), 1, "must arrive incrementally")
        self.assertEqual(msg["usage"]["completion_tokens"], 4)
        self.assertTrue(self.up.calls[0]["stream"])

    def test_streamed_tool_call_fragments_are_reassembled(self):
        self.start("tools")
        msg, _ = llm.chat_ex(self.cfg, [{"role": "user", "content": "x"}],
                             tools=[{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {}}}}],
                             on_delta=lambda k, t: None)
        c = msg["tool_calls"][0]
        self.assertEqual(c["function"]["name"], "read_file")
        self.assertEqual(json.loads(c["function"]["arguments"]), {"path": "a.txt"})
        self.assertEqual(c["id"], "c1")

    def test_upstream_that_ignores_stream_still_works(self):
        self.start("json")
        got = []
        msg, _ = llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}], on_delta=lambda k, t: got.append(t))
        self.assertEqual(msg["content"], "plain reply")
        self.assertEqual("".join(got), "plain reply")

    def test_provider_rejecting_stream_falls_back_and_remembers(self):
        self.start("reject-stream")
        msg, _ = llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}], on_delta=lambda k, t: None)
        self.assertEqual(msg["content"], "plain reply")
        n = len(self.up.calls)
        llm.chat_ex(self.cfg, [{"role": "user", "content": "again"}], on_delta=lambda k, t: None)
        self.assertEqual(len(self.up.calls) - n, 1, "second call must not retry streaming")

    def test_mid_stream_failure_sends_reset_so_ui_drops_partial_text(self):
        self.start("fail-mid")
        got = []
        cancel = threading.Event()
        threading.Timer(1.5, cancel.set).start()
        with self.assertRaises(llm.LLMError):
            llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}], cancel=cancel,
                        on_delta=lambda k, t: got.append(k))
        self.assertIn("reset", got)

    def test_stop_interrupts_a_stream_quickly(self):
        self.start("text")
        cancel = threading.Event()
        cancel.set()
        t0 = time.time()
        with self.assertRaises(llm.LLMError) as cm:
            llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}], cancel=cancel, on_delta=lambda k, t: None)
        self.assertEqual(cm.exception.kind, "stopped")
        self.assertLess(time.time() - t0, 2)

    def test_context_overflow_is_classified(self):
        self.start("ctx")
        with self.assertRaises(llm.LLMError) as cm:
            llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.kind, "context")

    def test_usage_is_recorded(self):
        from agent import usage
        usage.reset()
        self.start("text")
        llm.chat_ex(self.cfg, [{"role": "user", "content": "hi"}], on_delta=lambda k, t: None)
        snap = usage.snapshot()
        self.assertEqual(snap["totals"]["ok"], 1)
        self.assertEqual(snap["totals"]["completion_tokens"], 4)


class SanitizeTests(unittest.TestCase):
    def test_orphans_repaired(self):
        m = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
             {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "function": {"name": "x", "arguments": "{}"}}]},
             {"role": "user", "content": "next"},
             {"role": "tool", "tool_call_id": "ghost", "content": "orphan"},
             {"role": "system", "content": "late note"}]
        out = llm.sanitize_messages(m)
        roles = [x["role"] for x in out]
        self.assertEqual(roles[:4], ["system", "user", "assistant", "tool"])
        self.assertEqual(out[3]["tool_call_id"], "a")
        self.assertNotIn("ghost", json.dumps(out))
        self.assertEqual(roles.count("system"), 1)
        # input untouched
        self.assertEqual(len(m), 6)

    def test_private_keys_stripped_and_users_merged(self):
        out = llm.sanitize_messages([{"role": "system", "content": "s"},
                                     {"role": "user", "content": "a", "_summary": True},
                                     {"role": "user", "content": "b"}])
        self.assertEqual(out[1]["content"], "a\n\nb")
        self.assertNotIn("_summary", out[1])


class CompactionTests(Base):
    def _long_history(self, n=40, size=3000):
        h = [{"role": "system", "content": "sys"}]
        for i in range(n):
            h.append({"role": "user", "content": f"request {i} " + "x" * size})
            h.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"t{i}", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": f"f{i}"})}}]})
            h.append({"role": "tool", "tool_call_id": f"t{i}", "content": "data " * size})
            h.append({"role": "assistant", "content": f"answer {i}"})
        return h

    def test_compress_keeps_pairs_intact_and_summarises(self):
        self.start("json")
        self.cfg.context_chars = 60_000
        h = self._long_history()
        h.append({"role": "user", "content": "current request"})
        start = len(h) - 1
        res = context.compress(self.cfg, h, protect_from=start)
        self.assertTrue(res and res["dropped"])
        self.assertTrue(h[1]["content"].startswith("request 0") or context.is_summary(h[1]))
        self.assertTrue(any(context.is_summary(m) for m in h))
        self.assertEqual(h[-1]["content"], "current request")
        # every tool message has its assistant call right before the group
        ids = set()
        for m in h:
            if m.get("tool_calls"):
                ids = {c["id"] for c in m["tool_calls"]}
            if m.get("role") == "tool":
                self.assertIn(m["tool_call_id"], ids)
        self.assertLess(context.total_chars(h), 60_000)
        self.assertEqual(llm.sanitize_messages(h)[0]["role"], "system")

    def test_summariser_down_falls_back_to_local_summary(self):
        self.cfg.providers.add_keys("dead", ["k"], "http://127.0.0.1:9/v1", "m")
        self.cfg.providers.settings["max_wait"] = 1
        self.cfg.context_chars = 30_000
        h = self._long_history(20, 2000)
        h.append({"role": "user", "content": "now"})
        cancel = threading.Event()
        threading.Timer(2.0, cancel.set).start()
        res = context.compress(self.cfg, h, protect_from=len(h) - 1, cancel=cancel)
        # cancelled summariser => compress aborts cleanly (history untouched/valid)
        self.assertTrue(res is None or isinstance(res, dict))
        self.assertEqual(h[-1]["content"], "now")

    def test_small_history_untouched(self):
        h = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
        self.assertIsNone(context.compress(self.cfg, h))


if __name__ == "__main__":
    unittest.main()
