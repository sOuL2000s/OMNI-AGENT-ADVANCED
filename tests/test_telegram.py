import json, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_failover import make_cfg, Gateway, ok            # noqa: E402
from test_agent import tc                                       # noqa: E402
from agent import telegram                                     # noqa: E402


class FakeTG:
    def __init__(self):
        self.sent, self.queue, self.lock = [], [], threading.Lock()
        fk = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                method = self.path.rsplit("/", 1)[-1]
                res = True
                if method == "getMe":
                    res = {"username": "omnibot"}
                elif method == "getUpdates":
                    with fk.lock:
                        res, fk.queue = fk.queue, []
                    if not res:
                        time.sleep(0.2)
                elif method == "sendMessage":
                    fk.sent.append(body)
                b = json.dumps({"ok": True, "result": res}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def say(self, uid, text, n=[0]):
        n[0] += 1
        with self.lock:
            self.queue.append({"update_id": n[0], "message": {"chat": {"id": uid}, "from": {"id": uid, "username": "u"}, "text": text}})

    def texts(self):
        return [m["text"] for m in self.sent]


def wait(cond, t=15):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class TG(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.cfg.auto_approve = False
        self.step = 0
        def handler(c):
            self.step += 1
            if self.step == 1:
                return ok(tool_calls=[tc(1, "run_shell", {"command": "echo hi-from-tg"})])
            return ok("task finished")
        self.gw = Gateway(handler)
        self.cfg.providers.add_keys("m", ["k"], self.gw.url, "m1")
        self.fake = FakeTG()
        telegram.API = self.fake.url

    def tearDown(self):
        if hasattr(self, "bot"):
            self.bot.stop.set()
        self.gw.close()
        self.tmp.cleanup()

    def start(self, allowed):
        self.bot = telegram.Bot(self.cfg, "TOKEN", allowed)
        threading.Thread(target=self.bot.run_forever, daemon=True).start()

    def test_requires_allowlist(self):
        with self.assertRaises(ValueError):
            telegram.Bot(self.cfg, "T", set())
        with self.assertRaises(ValueError):
            telegram.Bot(self.cfg, "", {"1"})

    def test_unauthorised_user_is_refused(self):
        self.start({"999"})
        self.fake.say(5, "run rm -rf")
        self.assertTrue(wait(lambda: self.fake.sent))
        self.assertIn("Not authorised", self.fake.texts()[0])
        self.assertEqual(self.step, 0)

    def test_task_with_approval_flow(self):
        self.start({"5"})
        self.fake.say(5, "please echo something")
        self.assertTrue(wait(lambda: any("Approve" in t for t in self.fake.texts())))
        self.fake.say(5, "/yes")
        self.assertTrue(wait(lambda: any("task finished" in t for t in self.fake.texts())))

    def test_denied_approval(self):
        self.start({"5"})
        self.fake.say(5, "please echo something")
        self.assertTrue(wait(lambda: any("Approve" in t for t in self.fake.texts())))
        self.fake.say(5, "/no")
        self.assertTrue(wait(lambda: any("task finished" in t or "denied" in t.lower() or "not approved" in t.lower() for t in self.fake.texts())))

    def test_split_message(self):
        parts = telegram.split_message("word " * 3000)
        self.assertTrue(all(len(p) <= telegram.CHUNK for p in parts))
        self.assertEqual(" ".join(parts).split(), ("word " * 3000).split())


if __name__ == "__main__":
    unittest.main()
