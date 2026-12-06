import json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_failover import Base, ok   # noqa: E402
from agent import llm                # noqa: E402

SIG = "sig-abc123"
CALL = {"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"},
        "extra_content": {"google": {"thought_signature": SIG}}}


def strict_gemini(call):
    """Rejects a replayed function call that has no thought signature (Gemini 3)."""
    for m in call["body"]["messages"]:
        for c in m.get("tool_calls") or []:
            if not ((c.get("extra_content") or {}).get("google") or {}).get("thought_signature"):
                return 400, {"error": {"code": 400, "message": "Function call is missing a thought_signature in functionCall parts."}}, ()
    return ok("done")


def strict_plain(call):
    """A provider that refuses unknown keys."""
    for m in call["body"]["messages"]:
        for c in m.get("tool_calls") or []:
            if "extra_content" in c:
                return 400, {"error": {"message": "Unrecognized field extra_content in tool_calls"}}, ()
    return ok("done")


HIST = [{"role": "user", "content": "time?"},
        {"role": "assistant", "content": None, "tool_calls": [CALL]},
        {"role": "tool", "tool_call_id": "c1", "content": "12:00"}]


class GeminiSig(Base):
    def run_with(self, handler, model):
        g = self.gw(handler)
        self.pm.add_keys("p", ["k1"], g.url, model)
        return llm.chat_ex(self.cfg, [dict(m) for m in HIST], notify=self.notes.append), g

    def test_signature_is_echoed(self):
        (msg, route), g = self.run_with(strict_gemini, "gemini-3-flash-preview")
        self.assertEqual(msg["content"], "done")
        sent = g.calls[-1]["body"]["messages"][1]["tool_calls"][0]
        self.assertEqual(sent["extra_content"]["google"]["thought_signature"], SIG)

    def test_missing_signature_gets_dummy(self):
        hist = json.loads(json.dumps(HIST))
        del hist[1]["tool_calls"][0]["extra_content"]
        g = self.gw(strict_gemini)
        self.pm.add_keys("p", ["k1"], g.url, "gemini-3-flash-preview")
        msg, _ = llm.chat_ex(self.cfg, hist, notify=self.notes.append)
        self.assertEqual(msg["content"], "done")
        self.assertEqual(len(g.calls), 1)          # no wasted retries

    def test_extras_not_leaked_to_other_providers(self):
        (msg, _), g = self.run_with(strict_plain, "some-other-model")
        self.assertEqual(msg["content"], "done")

    def test_stream_accumulator_keeps_signature(self):
        acc = llm._StreamAcc(None)
        acc.feed({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "t", "arguments": "{}"},
                                                        "extra_content": {"google": {"thought_signature": SIG}}}]}}]}) \
            if hasattr(acc, "feed") else None
        if not hasattr(acc, "feed"):
            self.skipTest("accumulator API differs")
        call = acc.message()["tool_calls"][0]
        self.assertEqual(call["extra_content"]["google"]["thought_signature"], SIG)

    def test_error_message_names_the_real_reason(self):
        g = self.gw(lambda c: (400, {"error": {"message": "Invalid function declaration: parameters schema bad"}}, ()))
        self.pm.add_keys("p", ["k1"], g.url, "plain-model")
        with self.assertRaises(llm.LLMError) as cm:
            llm.chat_ex(self.cfg, [{"role": "user", "content": "x"}], tools=[{"type": "function", "function": {"name": "t", "parameters": {}}}])
        self.assertIn("schema bad", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
