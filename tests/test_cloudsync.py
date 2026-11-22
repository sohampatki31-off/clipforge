"""Cloud posting: only missing files are uploaded, the queue is sent, results are read back, and the local poster stays silent."""
import datetime, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock
from clipforge import cloudsync as C, scheduler as S

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 23, 10, 0, tzinfo=UTC)


class Resp(io.BytesIO):
    def __init__(self, body=b"{}", headers=None):
        super().__init__(body)
        self.headers = headers or {}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.queue = []
        self.meta = {}
        self.remote = {}                  # (cid, name) -> size already on the "Worker"
        self.sent = []                    # (method, path)
        self.queue_put = None
        self.worker_queue = []
        self.set_calls = []
        C._known.clear()
        self.addCleanup(C._known.clear)
        env = {"CLOUDPOSTER_URL": "https://poster.example", "CLOUDPOSTER_TOKEN": "tok"}
        pats = [mock.patch.dict("os.environ", env),
                mock.patch.object(S, "_now", lambda: NOW),
                mock.patch.object(S, "_load", lambda: [dict(i) for i in self.queue]),
                mock.patch.object(S, "_set", lambda qid, **kw: self.set_calls.append((qid, kw))),
                mock.patch.object(C.store, "load", lambda cid: dict(self.meta[cid])),
                mock.patch.object(C.store, "update", self._update),
                mock.patch.object(C.store, "folder", lambda cid: self.tmp / cid),
                mock.patch.object(C.instagram, "caption", lambda m: "CAP " + m["title"]),
                mock.patch.object(C, "_req", self._req)]
        for p in pats:
            p.start()
            self.addCleanup(p.stop)

    def _update(self, cid, **kw):
        self.meta[cid].update(kw)

    def add(self, cid, hours_from_now, status="scheduled", cover=True):
        d = self.tmp / cid
        d.mkdir()
        (d / "clip.mp4").write_bytes(b"v" * 10)
        if cover:
            (d / "thumbnail.jpg").write_bytes(b"i" * 4)
        self.meta[cid] = {"title": "T " + cid}
        self.queue.append({"id": "q-" + cid, "cid": cid, "at": (NOW + datetime.timedelta(hours=hours_from_now)).strftime("%Y-%m-%dT%H:%M:%SZ"), "status": status})

    def _req(self, method, path, data=None, headers=None, timeout=60):
        self.sent.append((method, path))
        if method == "HEAD":
            cid, name = path.split("/")[3], path.split("/")[4]
            if (cid, name) in self.remote:
                return Resp(headers={"x-size": str(self.remote[(cid, name)])})
            raise __import__("urllib.error").error.HTTPError("u", 404, "no", {}, io.BytesIO(b""))
        if method == "PUT" and "/admin/file/" in path:
            cid, name = path.split("/")[3], path.split("/")[4]
            self.remote[(cid, name)] = len(data.read())
            return Resp()
        if method == "PUT" and path == "/admin/queue":
            self.queue_put = json.loads(data)
            return Resp()
        if path == "/admin/queue":
            return Resp(json.dumps(self.worker_queue).encode())
        if path == "/admin/status":
            return Resp(json.dumps({"dry_run": False, "count": {}}).encode())
        raise AssertionError(path)


class TestSync(Base):
    def test_uploads_only_what_is_missing_and_sends_the_queue(self):
        self.add("clip-aaa", 2)
        self.add("clip-bbb", 5)
        self.remote[("clip-aaa", "clip.mp4")] = 10                     # this one is already there, same size
        r = C.sync()
        self.assertEqual(r["errors"], [])
        puts = [p for m, p in self.sent if m == "PUT" and "/admin/file/" in p]
        self.assertEqual(sorted(puts), ["/admin/file/clip-aaa/thumbnail.jpg", "/admin/file/clip-bbb/clip.mp4", "/admin/file/clip-bbb/thumbnail.jpg"])
        self.assertEqual([q["id"] for q in self.queue_put], ["clip-aaa", "clip-bbb"])
        self.assertEqual(self.queue_put[0]["caption"], "CAP T clip-aaa")
        self.assertTrue(self.queue_put[0]["has_cover"])
        self.assertNotIn("queue_id", self.queue_put[0])
        self.sent.clear()
        C.sync()                                                       # nothing changed: no uploads at all
        self.assertFalse([p for m, p in self.sent if m == "PUT" and "/admin/file/" in p])

    def test_skips_clips_already_on_instagram_cancelled_and_far_past(self):
        self.add("clip-ok1", 1)
        self.add("clip-done", 1)
        self.meta["clip-done"]["instagram_id"] = "123"
        self.add("clip-old1", -40)                                      # 40 h past its slot: the Worker would skip it anyway
        self.add("clip-canc", 1, status="cancelled")
        C.sync()
        self.assertEqual([q["id"] for q in self.queue_put], ["clip-ok1"])

    def test_posted_results_are_recorded_but_dry_runs_are_not(self):
        self.add("clip-real", -1)
        self.add("clip-dry1", -1)
        self.worker_queue = [{"id": "clip-real", "state": "posted", "media_id": "999", "permalink": "https://ig/x", "posted_at": "2026-11-23T09:00:00.000Z"},
                             {"id": "clip-dry1", "state": "posted", "media_id": "dry-run-clip-dry1", "posted_at": "2026-11-23T09:05:00.000Z"}]
        C.sync()
        self.assertEqual(self.meta["clip-real"].get("instagram_id"), "999")
        self.assertEqual(self.meta["clip-real"].get("instagram_url"), "https://ig/x")
        self.assertNotIn("instagram_id", self.meta["clip-dry1"])        # a dry run must never mark a clip as posted
        self.assertEqual([c[0] for c in self.set_calls], ["q-clip-real"])


class TestFreeTierGuards(Base):
    def test_second_sync_makes_no_per_file_requests(self):
        self.add("clip-aaa", 2)
        C.sync()
        self.sent.clear()
        C.sync()
        self.assertFalse([1 for m, p in self.sent if m == "HEAD"])        # known files are not asked about again

    def test_refuses_to_fill_the_free_bucket(self):
        self.add("clip-big1", 2)
        with mock.patch.object(C, "MAX_CLOUD_MB", 0.00001):
            r = C.sync()
        self.assertTrue(r["errors"])
        self.assertIn("safety limit", r["errors"][0])
        self.assertFalse([1 for m, p in self.sent if m == "PUT"])


class TestMode(Base):
    def test_local_poster_is_silent_in_cloud_mode(self):
        with mock.patch.object(C.config, "load", lambda: {"instagram": {"cloud": True, "auto_post": True}}), \
                mock.patch.object(S.instagram, "configured", lambda: True), \
                mock.patch.object(S.config, "load", lambda: {"instagram": {"cloud": True, "auto_post": True}}):
            self.assertTrue(C.enabled())
            self.assertFalse(S._ig_tick())

    def test_cloud_needs_both_the_flag_and_the_secrets(self):
        with mock.patch.object(C.config, "load", lambda: {"instagram": {"cloud": False}}):
            self.assertFalse(C.enabled())
        with mock.patch.object(C.config, "load", lambda: {"instagram": {"cloud": True}}), mock.patch.dict("os.environ", {"CLOUDPOSTER_URL": ""}):
            self.assertFalse(C.enabled())


if __name__ == "__main__":
    unittest.main()
