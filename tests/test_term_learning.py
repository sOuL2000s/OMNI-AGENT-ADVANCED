import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_failover import make_cfg                                  # noqa: E402
from agent import term, reflect, learnlog, loop                      # noqa: E402
from agent.tools import registry, skills                            # noqa: E402


def plain(s):
    return term.ANSI_RX.sub("", s)


class Term(unittest.TestCase):
    MD = ("# Title\n\nSome **bold** and `code`.\n\n- one\n- two\n\n```py\nx = 1\n```\n\n"
          "| a | b |\n|---|--:|\n| 1 | 22 |\n\n> quote\n")

    def test_markdown_structure(self):
        out = plain(term.render_markdown(self.MD, width=60))
        self.assertIn("Title", out)
        self.assertIn("• one", out)
        self.assertIn("x = 1", out)
        self.assertIn("┌", out)                       # table drawn
        self.assertIn("quote", out)
        self.assertNotIn("```", out)
        self.assertNotIn("**", out)

    def test_markdown_respects_width(self):
        long = "word " * 80
        for line in plain(term.render_markdown(long, width=50)).splitlines():
            self.assertLessEqual(len(line), 50)

    def test_panel_width_and_alignment(self):
        p = plain(term.panel("T", "hello " * 40, width=40)).splitlines()
        self.assertTrue(all(term.visible_len(l) == 40 for l in p), [len(l) for l in p])

    def test_visual_rows(self):
        self.assertEqual(term.visual_rows("a\n\nb", 80), 3)
        self.assertEqual(term.visual_rows("x" * 200, 80), 3)


class Learning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.cfg.auto_approve = True

    def tearDown(self):
        import gc; gc.collect()
        self.tmp.cleanup()

    BODY = ("1. Export the database dump with pg_dump\n2. Restore it into the staging server\n"
            "3. Run the migration script and compare row counts\n4. Report differences to the user\n")

    def test_relevant_skills(self):
        skills.save_skill(self.cfg, "postgres-migration", self.BODY,
                          description="Migrate a postgres database to staging and verify row counts", source="auto")
        skills.save_skill(self.cfg, "weekly-report", "1. Collect numbers\n2. Write the doc\n3. Email it\n4. Archive\n",
                          description="Build the weekly sales report document", source="user")
        got = skills.relevant(self.cfg, "please migrate the postgres database to staging")
        self.assertEqual(got[0][0], "postgres-migration")
        self.assertEqual(skills.relevant(self.cfg, "what is the weather today"), [])

    def test_system_prompt_hints_relevant_skill(self):
        skills.save_skill(self.cfg, "postgres-migration", self.BODY,
                          description="Migrate a postgres database to staging and verify row counts")
        sp = loop.system_prompt(self.cfg, "migrate the postgres database")
        self.assertIn("look relevant to THIS request", sp)
        self.assertIn("postgres-migration", sp)
        self.assertNotIn("look relevant to THIS request", loop.system_prompt(self.cfg, "tell me a joke"))
        h = loop.new_history(self.cfg)
        self.assertTrue(loop.refresh_system_prompt(self.cfg, h, "migrate the postgres database"))

    def test_lessons_saved_and_journaled(self):
        msgs = []
        reflect._apply(self.cfg, {"lessons": ["On this machine run tests with `python -m pytest`, plain pytest is missing",
                                              "api_key = sk-abcdefghijklmnopqrstuvwxyz"],
                                  "memories": ["User prefers short commit messages"]},
                       tool_ok=2, used_skills=[], notify=msgs.append)
        out = registry.call(self.cfg, "memory_search", {"query": "pytest tests machine"})
        self.assertIn("python -m pytest", out)
        self.assertNotIn("sk-abcdef", registry.call(self.cfg, "memory_search", {"query": "api_key"}))
        ev = learnlog.recent(self.cfg)
        kinds = {e["kind"] for e in ev}
        self.assertIn("lesson", kinds)
        self.assertIn("memory", kinds)
        self.assertTrue(any("lesson" in m for m in msgs))

    def test_reflect_triggers(self):
        self.cfg.reflect = True
        kw = dict(tool_fail=0, used_skills=[], final="done")
        self.assertFalse(reflect.should_reflect(self.cfg, tool_ok=1, **kw))
        self.assertTrue(reflect.should_reflect(self.cfg, tool_ok=1, corrected=True, **kw))     # user corrected us
        self.assertTrue(reflect.should_reflect(self.cfg, tool_ok=2, **dict(kw, tool_fail=1)))  # recovered failure
        self.assertFalse(reflect.should_reflect(self.cfg, tool_ok=9, tool_fail=0, used_skills=[], final="[error] x", corrected=True))

    def test_learnlog_bounded(self):
        for i in range(30):
            learnlog.record(self.cfg, "memory", f"event {i}")
        ev = learnlog.recent(self.cfg, 10)
        self.assertEqual(len(ev), 10)
        self.assertEqual(ev[0]["text"], "event 29")


if __name__ == "__main__":
    unittest.main()


class Logo(unittest.TestCase):
    def test_logo_rows_equal_width(self):
        rows = [term.visible_len(l) for l in term.logo_lines()]
        self.assertEqual(len(set(rows)), 1)
        self.assertEqual(rows[0], term.logo_width())

    def test_gradient_preserves_text(self):
        self.assertEqual(plain(term.gradient("omni agent")), "omni agent")


class ResponsiveUi(unittest.TestCase):
    def test_breakpoints_and_drawers_present(self):
        web = Path(__file__).resolve().parent.parent / "agent" / "web"
        html = "".join((web / f).read_text(encoding="utf-8") for f in ("index.html", "app.css", "app.js"))
        for needle in ("@media(max-width:1180px)", "@media(max-width:860px)", "leftopen", "touchend", "visibility:hidden",
                       'role="tablist"', 'id="rzStage"', 'href="/favicon.svg"', "aria-selected", "prefers-reduced-motion"):
            self.assertIn(needle, html)
