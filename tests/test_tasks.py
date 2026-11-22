"""Background clip jobs: stages move the percentage forward, one job per clip, failures are reported, finished jobs say 100."""
import threading, unittest
from clipforge import tasks


class TestTasks(unittest.TestCase):
    def setUp(self):
        tasks._jobs.clear()

    def test_stages_and_done(self):
        go, seen = threading.Event(), []

        def fn(progress):
            progress("plan")
            seen.append(tasks.view()["c1"]["pct"])
            progress("draw")
            go.wait(5)
            return "new cover"
        tasks.start("c1", "cover", fn)
        for _ in range(100):
            v = tasks.view()["c1"]
            if v["stage"] == "draw":
                break
            threading.Event().wait(0.02)
        self.assertEqual(v["state"], "running")
        self.assertGreaterEqual(v["pct"], 35)                        # drawing starts at 35%
        self.assertLess(v["pct"], 100)
        self.assertIn("Drawing", v["label"])
        with self.assertRaises(ValueError):                           # one job per clip
            tasks.start("c1", "cover", fn)
        go.set()
        for _ in range(100):
            if tasks.view()["c1"]["state"] == "done":
                break
            threading.Event().wait(0.02)
        v = tasks.view()["c1"]
        self.assertEqual((v["state"], v["pct"], v["summary"]), ("done", 100, "new cover"))
        self.assertGreaterEqual(seen[0], 25)

    def test_failure_reported(self):
        def fn(progress):
            raise RuntimeError("image router failed")
        tasks.start("c2", "cover", fn)
        for _ in range(100):
            if tasks.view()["c2"]["state"] != "running":
                break
            threading.Event().wait(0.02)
        v = tasks.view()["c2"]
        self.assertEqual(v["state"], "error")
        self.assertIn("image router failed", v["error"])


if __name__ == "__main__":
    unittest.main()
