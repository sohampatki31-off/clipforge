"""Review hub: merges ClipForge + clipops clips and routes approvals to the right tool. All network calls are mocked."""
import unittest
from unittest import mock
from clipforge import hub

CF_STATE = {"clips": [
    {"id": "a1", "title": "T1", "status": "new", "approved": False, "duration": 30, "score": 0.8, "source": {"title": "S", "channel": "C"},
     "thumbnail": True, "thumb_v": 5},
    {"id": "a2", "title": "T2", "status": "new", "approved": True, "duration": 30, "score": 0.5, "source": {}},
    {"id": "a3", "title": "T3", "status": "posted", "approved": True, "duration": 30, "score": 0.9, "source": {}, "youtube_url": "u"}],
    "queue": {"items": [{"cid": "a2", "at": "2026-11-22T14:00:00Z", "status": "scheduled"}, {"cid": "a1", "at": "x", "status": "cancelled"}]}}
CO = [{"id": 7, "title": "O1", "status": "pending", "start": 10, "end": 40, "score": 66, "source_title": "SRC", "media_url": "/media/x.mp4"},
      {"id": 8, "title": "O2", "status": "rejected", "start": 0, "end": 20, "score": 10, "media_url": "/media/y.mp4"}]


def fake_http(base, path, body=None, **kw):
    if path == "/api/state":
        return CF_STATE
    if path == "/api/candidates":
        return CO
    return {}


class TestHub(unittest.TestCase):
    def test_merge_statuses_and_order(self):
        with mock.patch.object(hub, "_http", fake_http):
            d = hub.clips()
        keys = [(x["tool"], x["id"], x["status"]) for x in d["items"]]
        self.assertEqual(keys[:2], [("clipforge", "a1", "review"), ("clipops", 7, "review")])      # review first, best score first
        self.assertIn(("clipforge", "a2", "approved"), keys)
        self.assertIn(("clipforge", "a3", "posted"), keys)
        self.assertIn(("clipops", 8, "rejected"), keys)
        self.assertEqual(d["counts"]["clipops"]["review"], 1)
        a2 = next(x for x in d["items"] if x["id"] == "a2")
        self.assertEqual(a2["scheduled_at"], "2026-11-22T14:00:00Z")                              # cancelled queue entries are ignored
        self.assertIsNone(next(x for x in d["items"] if x["id"] == "a1")["scheduled_at"])
        self.assertTrue(next(x for x in d["items"] if x["id"] == 7)["video"].startswith("http://localhost:8765/media/"))

    def test_one_tool_down_keeps_the_other(self):
        def half(base, path, body=None, **kw):
            if path == "/api/candidates":
                raise OSError("connection refused")
            return fake_http(base, path, body)
        with mock.patch.object(hub, "_http", half):
            d = hub.clips()
        self.assertIn("clipops", d["errors"])
        self.assertTrue(all(x["tool"] == "clipforge" for x in d["items"]))

    def test_approve_routes_to_each_tool(self):
        calls = []
        def rec(base, path, body=None, **kw):
            calls.append((base, path, body))
            return {}
        with mock.patch.object(hub, "_http", rec):
            r = hub.approve(hub.ApproveIn(items=[hub.Pick(tool="clipforge", id="a1"), hub.Pick(tool="clipops", id=7)], action="approve"))
            hub.approve(hub.ApproveIn(items=[hub.Pick(tool="clipops", id=7)], action="reject"))
        self.assertEqual(calls[0][:2], (hub.CLIPFORGE, "/api/clips/a1/approve?value=true"))
        self.assertEqual(calls[1], (hub.CLIPOPS, "/api/candidates/7/status", {"status": "approved"}))
        self.assertEqual(calls[2], (hub.CLIPOPS, "/api/candidates/7/status", {"status": "rejected"}))
        self.assertTrue(all(x["ok"] for x in r["results"]))
        self.assertEqual(r["scheduled"], {"created": 1})

    def test_clipforge_reject_and_bad_action_refused(self):
        with mock.patch.object(hub, "_http", fake_http):
            r = hub.approve(hub.ApproveIn(items=[hub.Pick(tool="clipforge", id="a1")], action="reject"))
            self.assertFalse(r["results"][0]["ok"])
            with self.assertRaises(Exception):
                hub.approve(hub.ApproveIn(items=[], action="delete"))



class TestHubAutostart(unittest.TestCase):
    def test_starts_only_when_port_is_free_and_enabled(self):
        with mock.patch.object(hub, "_port_open", return_value=True), mock.patch("subprocess.Popen") as pop:
            self.assertFalse(hub.start())                               # already running: do nothing
            pop.assert_not_called()
        with mock.patch.object(hub, "_port_open", return_value=False), mock.patch("subprocess.Popen") as pop, \
                mock.patch("atexit.register"), mock.patch("builtins.open", mock.mock_open()):
            self.assertTrue(hub.start())
            self.assertEqual(pop.call_args[0][0][1:], ["-m", "clipforge.hub"])
        cfg = {"hub": {"autostart": False}}
        with mock.patch.object(hub, "_port_open", return_value=False), mock.patch("subprocess.Popen") as pop, \
                mock.patch("clipforge.config.load", return_value=cfg):
            self.assertFalse(hub.start())                               # switched off in config.yaml
            pop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
