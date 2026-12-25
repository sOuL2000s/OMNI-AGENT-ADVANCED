"""Tests for 4.0: vision, attachments, voice, weak-model support, plan mode,
review, checkpoints, previews and steering. Offline; uses mock providers."""
import http.client
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_failover import Base, Gateway, make_cfg, ok                # noqa: E402
from test_agent import tc                                            # noqa: E402
from agent import checkpoints, llm, loop, media, safety, textcalls, transcribe, usercommands   # noqa: E402
from agent.tools import call, TOOLS                                  # noqa: E402
from agent.tools.registry import begin_images                        # noqa: E402
from agent.web import server                                         # noqa: E402


def png(path, color=(200, 30, 30), size=(40, 30)):
    from PIL import Image
    Image.new("RGB", size, color).save(path)
    return path


def has_image(body):
    return any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
               for m in body["messages"])


def text_of(body):
    return "\n".join(m["content"] if isinstance(m.get("content"), str) else
                     " ".join(p.get("text", "") for p in m.get("content") or []) for m in body["messages"])


class V4(Base):
    def setUp(self):
        super().setUp()
        for s in (llm.NO_VISION, llm.NO_TOOLS, llm.NO_EFFORT, llm._bridge_cache):
            s.clear()
        self.cfg.strict = False

    def pool(self, name, model, fn):
        g = self.gw(fn)
        self.pm.add_keys(name, ["key-" + name], g.url, model)
        return g

    def run_loop(self, text="hi", **kw):
        self.events = []
        hist = kw.pop("history", None) or loop.new_history(self.cfg)
        out = loop.run(self.cfg, hist, text, on_event=lambda k, t="", **e: self.events.append((k, t, e)), **kw)
        return out, hist


class Vision(V4):
    def msg(self):
        return media.build_message(self.cfg, "what is this?", [{"path": str(png(Path(self.tmp.name) / "a.png")), "name": "a.png"}])

    def test_attached_image_reaches_a_model_that_sees(self):
        g = self.pool("v", "gpt-4o", lambda c: ok("a red box"))
        out, _ = self.run_loop("what is this?", message=self.msg())
        self.assertEqual(out, "a red box")
        self.assertTrue(has_image(g.calls[0]["body"]))
        url = [p for m in g.calls[0]["body"]["messages"] if isinstance(m["content"], list) for p in m["content"] if p["type"] == "image_url"][0]
        self.assertTrue(url["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_blind_model_gets_a_description_from_another_model(self):
        blind = self.pool("blind", "llama-3.3-70b", lambda c: ok("it is a red box"))
        eyes = self.pool("eyes", "gemini-flash", lambda c: ok("DESCRIPTION: a red box, no text"))
        self.run_loop("what is this?", message=self.msg())
        self.assertFalse(has_image(blind.calls[0]["body"]))
        self.assertIn("DESCRIPTION: a red box", text_of(blind.calls[0]["body"]))
        self.assertTrue(has_image(eyes.calls[0]["body"]))

    def test_unknown_model_that_rejects_images_falls_back(self):
        def h(c):
            if has_image(c["body"]):
                return 400, {"error": {"message": "Invalid content type. image_url is only supported by certain models."}}, ()
            return ok("answered")
        g = self.pool("x", "mystery-7b", h)
        out, _ = self.run_loop("what is this?", message=self.msg())
        self.assertEqual(out, "answered")
        self.assertIn(("x", "mystery-7b"), llm.NO_VISION)
        self.assertIn("NOT VISIBLE", text_of(g.calls[-1]["body"]))       # told to admit it, not to guess

    def test_view_image_tool_shows_the_picture(self):
        png(self.cfg.workspace / "p.png")
        steps = iter([ok(tool_calls=[tc(1, "read_file", {"path": "p.png"})]), ok("saw it")])
        g = self.pool("v", "gpt-4o", lambda c: next(steps))
        _, hist = self.run_loop("look at p.png")
        self.assertTrue(has_image(g.calls[1]["body"]))
        roles = [m["role"] for m in g.calls[1]["body"]["messages"]]
        self.assertEqual(roles[-2:], ["tool", "user"])
        self.assertTrue(any(k == "tool_image" for k, _, _ in self.events))
        json.dumps(hist)                                                  # still serialisable

    def test_large_and_rotated_images_are_normalised(self):
        big = png(Path(self.tmp.name) / "b.png", size=(4000, 1000))
        mime, data = media.load_image(big)
        from PIL import Image
        self.assertEqual(max(Image.open(io.BytesIO(data)).size), media.MAX_SIDE)

    def test_documents_are_inlined(self):
        import docx
        d = docx.Document()
        d.add_paragraph("Quarterly target is 42 units")
        p = Path(self.tmp.name) / "r.docx"
        d.save(str(p))
        m = media.build_message(self.cfg, "summarise", [str(p)])
        self.assertIn("42 units", m["content"])
        self.assertEqual(m["_text"], "summarise")


class WeakModels(V4):
    def test_text_tool_calls_are_recognised(self):
        names = list(TOOLS)
        for s in ('<tool_call>{"name":"read_file","arguments":{"path":"a"}}</tool_call>',
                  '```json\n{"name":"read_file","arguments":{"path":"a"}}\n```',
                  '<function=read_file><parameter=path>a</parameter></function>',
                  '[TOOL_CALLS][{"name":"read_file","arguments":{"path":"a"}}]'):
            clean, calls = textcalls.rescue(s, names)
            self.assertEqual((len(calls), clean), (1, ""), s)
            self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"path": "a"})
        self.assertEqual(textcalls.rescue('In docs {"name":"read_file","arguments":{}} is an example, see?', names)[1], [])

    def test_model_without_tool_support_still_uses_tools(self):
        (self.cfg.workspace / "n.txt").write_text("the code is 7391")

        def h(c):
            if c["body"].get("tools"):
                return 400, {"error": {"message": "registry.ollama.ai/library/tiny does not support tools"}}, ()
            t = text_of(c["body"])
            if "7391" in t:
                return ok("The code is 7391.")
            self.assertIn("read_file(", t)
            return ok('<tool_call>{"name": "read_file", "arguments": {"path": "n.txt"}}</tool_call>')
        self.pool("o", "tiny", h)
        self.assertEqual(self.run_loop("read n.txt")[0], "The code is 7391.")

    def test_wrong_names_and_types_are_repaired(self):
        (self.cfg.workspace / "n.txt").write_text("a\nb\nc")
        self.assertIn("2\tb", call(self.cfg, "ReadFile", {"file_path": "n.txt", "start": "2", "end": "2"}))
        self.assertIn("unknown tool", call(self.cfg, "zzzz", {}))

    def test_edit_tolerates_indentation_and_keeps_crlf(self):
        f = self.cfg.workspace / "a.py"
        f.write_bytes(b"def f():\r\n    x = 1\r\n    return x\r\n")
        self.assertIn("syntax ok", call(self.cfg, "edit_file", {"path": "a.py", "old": "x = 1\nreturn x", "new": "x = 2\nreturn x"}))
        self.assertEqual(f.read_bytes(), b"def f():\r\n    x = 2\r\n    return x\r\n")
        self.assertIn("SYNTAX PROBLEM", call(self.cfg, "edit_file", {"path": "a.py", "old": "x = 2", "new": "x = ("}))
        self.assertIn("closest place", call(self.cfg, "edit_file", {"path": "a.py", "old": "return xx", "new": "y"}))

    def test_an_announcement_is_not_an_answer(self):
        (self.cfg.workspace / "n.txt").write_text("hello")
        steps = iter([ok("Sure. Let me read the file now."), ok(tool_calls=[tc(1, "read_file", {"path": "n.txt"})]), ok("It says hello.")])
        self.pool("m", "m", lambda c: next(steps))
        out, hist = self.run_loop("what is in n.txt")
        self.assertEqual(out, "It says hello.")
        self.assertTrue(any(m.get("_internal") for m in hist))

    def test_open_plan_items_send_it_back(self):
        todo = lambda s: tc(1, "todo", {"todos": [{"id": "1", "content": "x", "status": s}]})
        steps = iter([ok(tool_calls=[todo("in_progress")]), ok("All done!"), ok(tool_calls=[todo("completed")]), ok("Finished for real.")])
        self.pool("m", "m", lambda c: next(steps))
        self.assertEqual(self.run_loop("do x", session_id="s1")[0], "Finished for real.")

    def test_thinking_is_kept_out_of_the_answer(self):
        self.pool("m", "m", lambda c: ok("<think>hmm</think>\n42"))
        self.assertEqual(self.run_loop("6*7")[0], "42")

    def test_second_service_is_tried_when_the_first_rejects_the_request(self):
        self.pool("a", "m1", lambda c: (400, {"error": {"message": "something odd"}}, ()))
        self.pool("b", "m2", lambda c: ok("from b"))
        self.assertEqual(self.run_loop()[0], "from b")

    def test_busy_keys_never_hold_back_a_finished_answer(self):
        self.cfg.strict = True
        (self.cfg.workspace / "n.txt").write_text("x")
        n = []

        def h(c):
            n.append(1)
            if len(n) == 1:
                return ok(tool_calls=[tc(1, "read_file", {"path": "n.txt"})])
            return ok("y" * 200) if len(n) == 2 else (429, {"error": {"message": "rate limited, retry in 60s"}}, ())
        self.pool("m", "m", h)
        t = time.time()
        self.assertEqual(self.run_loop("read")[0], "y" * 200)
        self.assertLess(time.time() - t, 6)
        self.assertEqual(len(n), 3)

    def test_review_in_thorough_mode_fixes_the_answer(self):
        seen = []

        def h(c):
            t = text_of(c["body"])
            if "You are the reviewer" in t:
                seen.append(1)
                return ok('{"ok": false, "problems": ["The total is wrong: 2+2 is 4"]}')
            return ok("The total is 4." if "automatic review" in t else "The total is 5. " + "x" * 420)
        self.pool("m", "m", h)
        self.assertEqual(self.run_loop("2+2", effort="deep")[0], "The total is 4.")
        self.assertEqual(len(seen), 1)


class Modes(V4):
    def test_plan_mode_cannot_write(self):
        steps = iter([ok(tool_calls=[tc(1, "write_file", {"path": "x.txt", "content": "no"})]), ok("1. Create x.txt")])
        g = self.pool("m", "m", lambda c: next(steps))
        self.run_loop("make x.txt", mode="plan")
        self.assertFalse((self.cfg.workspace / "x.txt").exists())
        offered = {t["function"]["name"] for t in g.calls[0]["body"]["tools"]}
        self.assertIn("read_file", offered)
        self.assertFalse(offered & {"write_file", "run_shell", "execute_python", "browser", "computer"})

    def test_messages_sent_while_working_are_used(self):
        box = [{"role": "user", "content": "use metric units"}]
        (self.cfg.workspace / "n.txt").write_text("x")
        steps = iter([ok(tool_calls=[tc(1, "read_file", {"path": "n.txt"})]), ok("ok, metric")])
        g = self.pool("m", "m", lambda c: next(steps))

        def take():
            got, box[:] = list(box), []
            return got
        self.run_loop("go", inbox=take)
        self.assertIn("use metric units", text_of(g.calls[1]["body"]))

    def test_checkpoint_and_undo(self):
        f = self.cfg.workspace / "n.txt"
        f.write_text("one\n")
        steps = iter([ok(tool_calls=[tc(1, "write_file", {"path": "n.txt", "content": "two\n"}),
                                     tc(2, "write_file", {"path": "new.txt", "content": "n"})]), ok("done")])
        self.pool("m", "m", lambda c: next(steps))
        self.run_loop("change it", session_id="abc")
        ch = [e for k, _, e in self.events if k == "changes"][0]
        self.assertEqual({x["status"] for x in ch["files"]}, {"edited", "created"})
        self.assertIn("-one", checkpoints.changes(self.cfg, "abc", ch["turn"])[0]["diff"])
        f.write_text("mine\n")
        self.assertEqual(checkpoints.revert(self.cfg, "abc", ch["turn"], str(f))["conflicts"], [str(f)])
        checkpoints.revert(self.cfg, "abc", ch["turn"], force=True)
        self.assertEqual(f.read_text(), "one\n")
        self.assertFalse((self.cfg.workspace / "new.txt").exists())

    def test_hook_can_block_a_tool(self):
        (self.cfg.data_dir / "hooks.json").write_text(json.dumps({"PreToolUse": [
            {"matcher": "write_file", "command": f'"{sys.executable}" -c "print(\'not today\'); raise SystemExit(2)"'}]}))
        steps = iter([ok(tool_calls=[tc(1, "write_file", {"path": "x", "content": "y"})]), ok("blocked")])
        self.pool("m", "m", lambda c: next(steps))
        _, hist = self.run_loop("write")
        self.assertIn("not today", next(m["content"] for m in hist if m["role"] == "tool"))

    def test_custom_commands(self):
        d = self.cfg.workspace / ".omni" / "commands"
        d.mkdir(parents=True)
        (d / "review.md").write_text("---\ndescription: Review a file\n---\nReview $1 carefully.")
        self.assertEqual(usercommands.expand(self.cfg, "/review a.py"), "Review a.py carefully.")
        self.assertEqual(usercommands.expand(self.cfg, "/nope x"), "/nope x")
        self.assertEqual(usercommands.listing(self.cfg)[0][1], "Review a file")


class Shell(V4):
    def test_timeout_and_stop_work_on_silent_commands(self):
        quiet = f'"{sys.executable}" -c "import time; time.sleep(30)"'
        t = time.time()
        self.assertIn("TIMED OUT", call(self.cfg, "run_shell", {"command": quiet, "timeout": 1}))
        self.assertLess(time.time() - t, 8)

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_stopping_a_background_job_spares_omni(self):
        out = call(self.cfg, "run_shell", {"command": "sleep 30", "background": True})
        pid = int(re.search(r"pid (\d+)", out).group(1))
        self.assertNotEqual(os.getpgid(pid), os.getpgid(0))
        self.assertIn("stopped", call(self.cfg, "stop_background", {"job_id": re.search(r"job_id: (\w+)", out).group(1)}))

    def test_curl_search_backend_starts(self):
        from agent.tools import web
        try:
            web._search_curl("x", 1)
        except RuntimeError:
            pass                       # offline is fine; it used to raise TypeError


class MacDesktop(unittest.TestCase):
    """The macOS backend, with the system libraries replaced by a recorder."""

    def setUp(self):
        from agent import macgui
        self.log = log = []
        self.at = macgui._Point(500, 400)
        me = self

        class Lib:
            trusted = True

            def __getattr__(self, name):
                def fn(*a):
                    if name == "AXIsProcessTrusted":
                        return Lib.trusted
                    if name in ("CGDisplayPixelsWide", "CGDisplayPixelsHigh"):
                        return 1440 if name.endswith("Wide") else 900
                    if name == "CGEventGetLocation":
                        return me.at
                    if name not in ("CGMainDisplayID", "CGEventCreate", "CFRelease"):
                        log.append((name.replace("CGEvent", ""), a))
                    return 1
                return fn
        self.Lib, self.m = Lib, macgui.MacGui((Lib(), Lib()))
        self.macgui = macgui

    def test_click_hotkey_and_unicode(self):
        self.m.doubleClick(10, 20)
        kinds = [a[1] for n, a in self.log if n == "CreateMouseEvent"]
        self.assertEqual(kinds, [5, 1, 2, 1, 2])
        self.assertEqual([a[2] for n, a in self.log if n == "SetIntegerValueField"], [1, 1, 2, 2])
        self.log.clear()
        self.m.hotkey("command", "s")
        self.assertEqual([(a[1], a[2]) for n, a in self.log if n == "CreateKeyboardEvent"],
                         [(55, True), (1, True), (1, False), (55, False)])
        self.assertEqual([a[1] for n, a in self.log if n == "SetFlags"], [1 << 20] * 3 + [0])
        self.log.clear()
        self.m.write("\u0995\U0001f600\n")
        self.assertEqual([a[1] for n, a in self.log if n == "KeyboardSetUnicodeString"], [1, 1, 2, 2])

    def test_corner_aborts_and_missing_permission_is_explained(self):
        self.at = self.macgui._Point(0, 0)
        with self.assertRaises(self.m.FailSafeException):
            self.m.click(5, 5)
        self.Lib.trusted = False
        with self.assertRaisesRegex(ValueError, "Accessibility"):
            self.m.click(5, 5)


class Install(unittest.TestCase):
    def test_doctor_passes_here(self):
        from agent import doctor
        self.assertEqual(doctor.run(), 0)


class Voice(V4):
    def test_uses_an_existing_key_and_drops_ghost_text(self):
        got = {}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                got["path"], got["body"] = self.path, self.rfile.read(int(self.headers["Content-Length"]))
                b = json.dumps({"text": got.get("say", "hello there")}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertFalse(transcribe.status(self.cfg)["ok"])
            self.pm.add_keys("speech", ["k"], f"http://127.0.0.1:{srv.server_port}/v1", "chat")
            self.pm.get("speech-1").models = ["chat", "whisper-large-v3"]
            r = transcribe.transcribe(self.cfg, b"RIFF....", "speech.wav", "bn-IN")
            self.assertEqual((r["text"], r["model"]), ("hello there", "whisper-large-v3"))
            self.assertTrue(got["path"].endswith("/audio/transcriptions"))
            self.assertIn(b'name="language"\r\n\r\nbn', got["body"])
            got["say"] = "Thank you."
            self.assertEqual(transcribe.transcribe(self.cfg, b"RIFF....")["text"], "")
        finally:
            srv.shutdown()
            srv.server_close()


class Web(V4):
    SID = "abcdef0123456789"

    def setUp(self):
        super().setUp()
        self.app = server.App(self.cfg, "tok", {"127.0.0.1"})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, raw=None, cookie=True):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=20)
        c.request(method, path, body=raw if raw is not None else (json.dumps(body) if body is not None else None),
                  headers={"X-Omni": "1", **({"Cookie": "omni_token=tok"} if cookie else {})})
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data), r
        except ValueError:
            return r.status, data, r

    def wait(self):
        end = time.time() + 15
        while self.app.session(self.SID).busy and time.time() < end:
            time.sleep(0.05)

    def test_attach_send_and_history(self):
        g = self.pool("v", "gpt-4o", lambda c: ok("a red box"))
        raw = png(Path(self.tmp.name) / "a.png").read_bytes()
        st, up, _ = self.req("POST", f"/api/attach?session={self.SID}&name=../../a.png", raw=raw)
        self.assertEqual((st, up["name"], up["kind"]), (200, "a.png", "image"))
        self.assertEqual(self.req("GET", up["url"])[1], raw)
        self.assertEqual(self.req("GET", up["url"][:-4] + "0000")[0], 403)
        st, _, _ = self.req("POST", "/api/chat", {"session": self.SID, "text": "what?", "files": [up, {"path": "/etc/passwd"}]})
        self.assertEqual(st, 200)
        self.wait()
        self.assertTrue(has_image(g.calls[0]["body"]))
        self.assertNotIn("passwd", text_of(g.calls[0]["body"]))
        items = self.req("GET", f"/api/history?session={self.SID}")[1]["items"]
        self.assertEqual((items[0]["text"], items[0]["files"][0]["kind"], items[-1]["text"]), ("what?", "image", "a red box"))
        # trying again keeps the picture
        self.req("POST", "/api/chat/retry", {"session": self.SID})
        self.wait()
        self.assertTrue(has_image(g.calls[1]["body"]))

    def test_preview_is_sandboxed_and_contained(self):
        (self.cfg.workspace / "site").mkdir()
        (self.cfg.workspace / "site" / "i.html").write_text("<h1>x</h1>")
        (self.cfg.workspace / "secret.txt").write_text("s")
        st, d, _ = self.req("POST", "/api/preview", {"path": "site/i.html"})
        st, body, r = self.req("GET", d["url"], cookie=False)
        self.assertEqual((st, body), (200, b"<h1>x</h1>"))
        self.assertIn("sandbox", r.getheader("Content-Security-Policy"))
        self.assertNotIn("allow-same-origin", r.getheader("Content-Security-Policy"))
        self.assertEqual(self.req("GET", d["url"].replace("i.html", "..%2Fsecret.txt"), cookie=False)[0], 404)
        self.assertEqual(self.req("GET", "/preview/wrong/i.html", cookie=False)[0], 404)
        self.assertEqual(self.req("POST", "/api/preview", {"path": "/etc/hostname"})[0], 404)
        r = self.req("GET", "/api/file?path=site/i.html&inline=1")[2]
        self.assertIn("sandbox", r.getheader("Content-Security-Policy"))

    def test_question_round_trip(self):
        steps = iter([ok(tool_calls=[tc(1, "ask_user", {"question": "Which?", "options": ["A", "B"]})]), ok("B it is")])
        g = self.pool("m", "m", lambda c: next(steps))
        self.req("POST", "/api/chat", {"session": self.SID, "text": "go"})
        end, q = time.time() + 10, None
        while time.time() < end and not q:
            q = next(iter(self.req("GET", f"/api/history?session={self.SID}")[1]["pending"]), None)
            time.sleep(0.05)
        self.assertEqual((q["question"], q["options"]), (True, ["A", "B"]))
        self.req("POST", "/api/answer", {"session": self.SID, "id": q["id"], "answer": "B"})
        self.wait()
        self.assertIn("The user answered: B", text_of(g.calls[1]["body"]))

    def test_assets_and_csp(self):
        for p in ("/app.css", "/app.js", "/schibsted.woff2", "/temml.min.js"):
            self.assertEqual(self.req("GET", p, cookie=False)[0], 200, p)
        csp = self.req("GET", "/")[2].getheader("Content-Security-Policy")
        self.assertIn("script-src 'self'", csp)


@unittest.skipUnless(os.environ.get("OMNI_TEST_BROWSER"), "set OMNI_TEST_BROWSER=1 to drive a real browser")
class RealBrowser(V4):
    def test_form(self):
        (self.cfg.workspace / "p.html").write_text(
            "<title>T</title><label>Name <input id=n></label><input type=password>"
            "<button onclick=\"o.textContent='Hello '+n.value\">Go</button><p id=o></p>")
        import functools
        from http.server import SimpleHTTPRequestHandler
        h = functools.partial(SimpleHTTPRequestHandler, directory=str(self.cfg.workspace))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        from agent.tools import browser
        try:
            b = lambda **k: call(self.cfg, "browser", k)
            self.assertIn('[1] textbox "Name"', b(action="open", url=f"127.0.0.1:{srv.server_port}/p.html"))
            b(action="type", ref=1, text="Asha")
            self.assertIn("password field", b(action="type", ref=2, text="x"))
            self.assertIn("Hello Asha", b(action="click", ref=3))
            box = begin_images()
            b(action="screenshot")
            self.assertEqual(len(box), 1)
        finally:
            browser.shutdown()
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
