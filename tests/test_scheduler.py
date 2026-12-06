import sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent import scheduler


def ts(*a):
    return time.mktime((*a, 0, 0, -1))


class Cron(unittest.TestCase):
    def test_every_minute_and_step(self):
        t0 = ts(2026, 12, 6, 12, 0, 30)
        self.assertEqual(scheduler.next_cron("* * * * *", t0), ts(2026, 12, 6, 12, 1, 0))
        self.assertEqual(scheduler.next_cron("*/15 * * * *", t0), ts(2026, 12, 6, 12, 15, 0))

    def test_daily_and_weekdays(self):
        t0 = ts(2026, 12, 6, 12, 0, 0)       # Sunday
        self.assertEqual(scheduler.next_cron("0 9 * * *", t0), ts(2026, 12, 7, 9, 0, 0))
        self.assertEqual(scheduler.next_cron("30 8 * * mon-fri", t0), ts(2026, 12, 7, 8, 30, 0))
        self.assertEqual(scheduler.next_cron("@daily", t0), ts(2026, 12, 7, 0, 0, 0))

    def test_month_rollover_and_names(self):
        t0 = ts(2026, 12, 31, 23, 59, 0)
        self.assertEqual(scheduler.next_cron("0 0 1 jan *", t0), ts(2027, 1, 1, 0, 0, 0))
        self.assertEqual(scheduler.next_cron("0 0 * * sun", ts(2026, 12, 7, 1, 0, 0)), ts(2026, 12, 13, 0, 0, 0))

    def test_invalid(self):
        for bad in ("", "* * * *", "61 * * * *", "a b c d e", "*/0 * * * *"):
            with self.assertRaises(ValueError):
                scheduler.next_cron(bad, time.time())


class Jobs(unittest.TestCase):
    def test_add_variants(self):
        with tempfile.TemporaryDirectory() as d:
            scheduler.configure(Path(d))
            scheduler._jobs.clear()
            c = scheduler.add("c", "p", cron="0 9 * * *")
            self.assertGreater(c["next_at"], time.time())
            o = scheduler.add("o", "p", run_at=time.time() + 100)
            self.assertTrue(o["once"])
            e = scheduler.add("e", "p", every=60)
            self.assertEqual(e["every"], 60)
            with self.assertRaises(ValueError):
                scheduler.add("bad", "p")
            self.assertEqual(len(scheduler.list_jobs()), 3)
            scheduler._jobs.clear()


if __name__ == "__main__":
    unittest.main()
