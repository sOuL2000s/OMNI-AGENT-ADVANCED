"""Skills v2, memory (FTS + session search), todo, execute_python, reflection apply."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_failover import make_cfg                                  # noqa: E402
from agent import reflect, tools                                    # noqa: E402
from agent.tools import registry                                    # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.cfg.auto_approve = True

    def tearDown(self):
        import gc
        gc.collect()
        self.tmp.cleanup()

    def call(self, _tool, **a):
        return registry.call(self.cfg, _tool, a)


class Skills(Base):
    BODY = ("1. Read the file\n2. Run the tests with pytest -q\n3. Summarise failures with file:line references\n"
            "4. If a test is flaky, rerun it twice before reporting\n5. Finish with a one-paragraph summary for the user\n")

    def test_save_list_read_patch_rollback(self):
        r = self.call("skill_save", name="triage", description="Triage failing tests", body=self.BODY)
        self.assertNotIn("ERROR", r, r)
        self.assertIn("triage", self.call("skill_list"))
        self.assertIn("pytest", self.call("skill_read", name="triage"))
        r = self.call("skill_patch", name="triage", old="Read the file", new="Open the failing file")
        self.assertNotIn("ERROR", r, r)
        self.assertIn("Open the failing file", self.call("skill_read", name="triage"))
        r = self.call("skill_rollback", name="triage")
        self.assertNotIn("ERROR", r, r)
        self.assertIn("Read the file", self.call("skill_read", name="triage"))

    def test_bad_names_rejected(self):
        self.assertIn("ERROR", self.call("skill_save", name="../evil", description="x", body=self.BODY))


class Memory(Base):
    def test_save_search_and_dedupe(self):
        self.assertEqual(self.call("memory_store_fact", key="editor", value="uses neovim")[:5] != "ERROR", True)
        self.call("memory_save", text="The user's project is called Falcon and deploys to Fly.io")
        out = self.call("memory_search", query="Falcon deploy")
        self.assertIn("Falcon", out)
        out = self.call("memory_search", query="zzzzqqqq nothing")
        self.assertNotIn("Falcon", out)

    def test_session_search(self):
        from agent.tools import memory
        memory.index_session(self.cfg, "abcdef0123456789",
                             [{"role": "user", "content": "refactor kubernetes helm chart"},
                              {"role": "assistant", "content": "I rewrote the helm chart values for the staging cluster"}],
                             "helm refactor")
        out = self.call("session_search", query="helm chart")
        self.assertIn("helm", out.lower())
        memory.forget_session(self.cfg, "abcdef0123456789")
        self.assertNotIn("helm", self.call("session_search", query="helm chart").lower())


class Agentic(Base):
    def test_todo_roundtrip(self):
        r = self.call("todo", todos=[{"id": "1", "content": "write code", "status": "in_progress"},
                                     {"id": "2", "content": "test it", "status": "pending"}])
        self.assertNotIn("ERROR", r, r)
        self.assertIn("write code", r)

    def test_execute_python(self):
        r = self.call("execute_python", code="print(sum(range(10)))")
        self.assertIn("45", r)
        r = self.call("execute_python", code="raise ValueError('boom')")
        self.assertIn("boom", r)

    def test_execute_python_timeout(self):
        r = self.call("execute_python", code="import time; time.sleep(30)", timeout=1)
        self.assertRegex(r.lower(), "timed out|timeout")

    def test_denied_tools_hidden_from_children(self):
        registry.set_run(denied={"delegate_task"})
        try:
            names = [s["function"]["name"] for s in registry.schemas(denied={"delegate_task"})]
            self.assertNotIn("delegate_task", names)
            self.assertIn("ERROR", registry.call(self.cfg, "delegate_task", {"tasks": [{"goal": "x"}]}))
        finally:
            registry.set_run(denied=set())


class Reflection(Base):
    def test_apply_creates_skill_memory_and_filters_secrets(self):
        body = "1. Fetch the CSV\n2. Clean the columns\n3. Plot the weekly totals\n4. Save the chart to out.png\n" * 2
        data = {"memories": ["User prefers charts saved as PNG files", "api_key = sk-abcdefghijklmnopqrstuvwxyz"],
                "skill_create": {"name": "Weekly Chart", "description": "Plot weekly totals from CSV", "body": body}}
        msgs = []
        reflect._apply(self.cfg, data, tool_ok=5, used_skills=[], notify=msgs.append)
        self.assertIn("weekly-chart", self.call("skill_list").lower().replace("_", "-"))
        mem = self.call("memory_search", query="PNG charts")
        self.assertIn("PNG", mem)
        self.assertNotIn("sk-abcdefghijkl", self.call("memory_search", query="api_key"))
        self.assertTrue(msgs)

    def test_should_reflect_gates(self):
        self.cfg.reflect = False
        self.assertFalse(reflect.should_reflect(self.cfg, tool_ok=9, tool_fail=0, used_skills=[], final="done"))
        self.cfg.reflect = True
        self.assertFalse(reflect.should_reflect(self.cfg, tool_ok=0, tool_fail=0, used_skills=[], final="hi"))
        self.assertTrue(reflect.should_reflect(self.cfg, tool_ok=9, tool_fail=0, used_skills=[], final="done"))
        self.assertFalse(reflect.should_reflect(self.cfg, tool_ok=9, tool_fail=0, used_skills=[], final="[error] x"))


if __name__ == "__main__":
    unittest.main()
