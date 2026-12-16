"""Shorts Uploader: time zones, scheduling, metadata and the upload flow, with a fake YouTube (nothing real is called)."""
import sys, tempfile, unittest, datetime as dt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "shorts_uploader"))
import core


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        (t / "videos").mkdir(); (t / "data").mkdir()
        self._old = (core.VIDEOS, core.DATA)
        core.VIDEOS, core.DATA = t / "videos", t / "data"

    def tearDown(self):
        core.VIDEOS, core.DATA = self._old
        self.tmp.cleanup()

    def video(self, name="my_first-clip.mp4"):
        (core.VIDEOS / name).write_bytes(b"x")
        core.scan()
        return core.items()[-1]


class TestTime(unittest.TestCase):
    def test_kolkata_is_utc_plus_530(self):
        self.assertEqual(core.rfc3339(core.to_utc("2026-12-20", "18:30", "Asia/Kolkata")), "2026-12-20T13:00:00Z")

    def test_new_york_winter_and_summer(self):
        self.assertEqual(core.rfc3339(core.to_utc("2026-12-20", "09:00", "America/New_York")), "2026-12-20T14:00:00Z")
        self.assertEqual(core.rfc3339(core.to_utc("2026-07-20", "09:00", "America/New_York")), "2026-07-20T13:00:00Z")

    def test_nonexistent_dst_time_refused(self):
        with self.assertRaises(ValueError):
            core.to_utc("2026-03-08", "02:30", "America/New_York")

    def test_bad_inputs(self):
        for args in (("2026-12-20", "25:00", "UTC"), ("20-12-2026", "10:00", "UTC"), ("2026-12-20", "10:00", "Mars/Base")):
            with self.assertRaises(ValueError):
                core.to_utc(*args)

    def test_past_and_too_soon_refused(self):
        now = dt.datetime(2026, 12, 16, 10, 0, tzinfo=dt.timezone.utc)
        with self.assertRaises(ValueError):
            core.check_future(now + dt.timedelta(minutes=5), now)
        core.check_future(now + dt.timedelta(minutes=11), now)

    def test_daily_slots_skip_past_and_keep_wall_clock(self):
        now = dt.datetime(2026, 12, 16, 4, 0, tzinfo=dt.timezone.utc)          # 09:30 in Kolkata
        s = core.daily_slots("2026-12-16", ["18:00", "09:00"], 3, "Asia/Kolkata", now)
        self.assertEqual(s, [("2026-12-16", "18:00"), ("2026-12-17", "09:00"), ("2026-12-17", "18:00")])

    def test_daily_slots_need_a_time(self):
        with self.assertRaises(ValueError):
            core.daily_slots("2026-12-16", [" "], 1, "UTC")


class TestText(unittest.TestCase):
    S = {**core.DEFAULTS}

    def test_tags_cleaned_and_capped(self):
        self.assertEqual(core.clean_tags("#GTA, gta ,  fun,<b>"), ["GTA", "fun", "b"])
        self.assertLessEqual(sum(len(t) + 1 for t in core.clean_tags(["x" * 50] * 40)), 500)

    def test_body_adds_shorts_and_schedule_forces_private(self):
        b = core.build_body({"file": "a.mp4", "title": "Hi <there>", "description": "d", "tags": ["a"]}, self.S, "2026-12-20T13:00:00Z")
        self.assertEqual(b["snippet"]["title"], "Hi there")
        self.assertTrue(b["snippet"]["description"].endswith("#Shorts"))
        self.assertEqual(b["status"]["privacyStatus"], "private")
        self.assertEqual(b["status"]["publishAt"], "2026-12-20T13:00:00Z")

    def test_body_post_now_uses_privacy_and_no_duplicate_hashtag(self):
        b = core.build_body({"file": "a.mp4", "title": "t", "description": "love #shorts", "tags": []}, {**self.S, "description_footer": "Follow me"}, None)
        self.assertEqual(b["status"]["privacyStatus"], "public")
        self.assertNotIn("publishAt", b["status"])
        self.assertEqual(b["snippet"]["description"].lower().count("#shorts"), 1)
        self.assertIn("Follow me", b["snippet"]["description"])

    def test_warnings(self):
        self.assertEqual(core.warnings_for({"seconds": 59, "width": 1080, "height": 1920}), [])
        self.assertEqual(len(core.warnings_for({"seconds": 200, "width": 1920, "height": 1080})), 2)


class TestQueue(Base):
    def test_scan_adds_once_and_titles_from_filename(self):
        i = self.video()
        self.assertEqual(i["title"], "My first clip")
        self.assertEqual(core.scan(), 0)
        self.assertEqual(len(core.items()), 1)

    def test_edit_validates_schedule(self):
        i = self.video()
        with self.assertRaises(ValueError):
            core.edit(i["id"], {"schedule": {"date": "2020-01-01", "time": "10:00", "tz": "UTC"}})
        future = (dt.date.today() + dt.timedelta(days=3)).isoformat()
        e = core.edit(i["id"], {"title": "New", "tags": "a, b", "schedule": {"date": future, "time": "10:00", "tz": "Asia/Kolkata"}})
        self.assertEqual((e["title"], e["tags"], e["schedule"]["tz"]), ("New", ["a", "b"], "Asia/Kolkata"))
        self.assertIsNone(core.edit(i["id"], {"schedule": None})["schedule"])

    def test_remove_hides_but_is_not_re_added(self):
        i = self.video()
        core.remove(i["id"])
        core.scan()
        self.assertEqual(core.items(), [])
        self.assertTrue((core.VIDEOS / "my_first-clip.mp4").exists())

    def test_auto_schedule_fills_in_order(self):
        a, b, c = self.video("a.mp4"), self.video("b.mp4"), self.video("c.mp4")
        start = (dt.date.today() + dt.timedelta(days=2)).isoformat()
        out = core.auto_schedule(start, ["09:00", "18:00"], "Asia/Kolkata")
        self.assertEqual([(o["schedule"]["date"] == start, o["schedule"]["time"]) for o in out], [(True, "09:00"), (True, "18:00"), (False, "09:00")])


class TestUpload(Base):
    @staticmethod
    def fake(seen, privacy=None):
        def up(path, body, progress):
            seen.append(body)
            progress(50)
            return {"id": "abc123", "status": {"privacyStatus": privacy or body["status"]["privacyStatus"]}}
        return up

    def test_post_now(self):
        i, seen = self.video(), []
        r = core.upload_one(i["id"], self.fake(seen))
        self.assertEqual((r["status"], r["youtube_url"]), ("posted", "https://youtube.com/shorts/abc123"))
        self.assertNotIn("publishAt", seen[0]["status"])
        self.assertEqual(len(core.uploads_last_24h()), 1)

    def test_scheduled_upload_sends_utc_time(self):
        i, seen = self.video(), []
        d = (dt.date.today() + dt.timedelta(days=5)).isoformat()
        core.edit(i["id"], {"schedule": {"date": d, "time": "18:30", "tz": "Asia/Kolkata"}})
        r = core.upload_one(i["id"], self.fake(seen))
        self.assertEqual(r["status"], "scheduled")
        self.assertEqual(seen[0]["status"]["publishAt"], d + "T13:00:00Z")
        self.assertEqual(seen[0]["status"]["privacyStatus"], "private")

    def test_failure_is_recorded_and_retryable(self):
        i = self.video()
        def boom(*a):
            raise RuntimeError("network down")
        with self.assertRaises(RuntimeError):
            core.upload_one(i["id"], boom)
        self.assertEqual((core.get(i["id"])["status"], core.get(i["id"])["error"]), ("error", "network down"))
        self.assertEqual(core.upload_one(i["id"], self.fake([]))["status"], "posted")

    def test_never_uploads_twice(self):
        i = self.video()
        core.upload_one(i["id"], self.fake([]))
        with self.assertRaises(RuntimeError):
            core.upload_one(i["id"], self.fake([]))

    def test_daily_limit(self):
        core.save_settings({"max_uploads_per_day": 1})
        a, b = self.video("a.mp4"), self.video("b.mp4")
        core.upload_one(a["id"], self.fake([]))
        with self.assertRaises(RuntimeError):
            core.upload_one(b["id"], self.fake([]))

    def test_scheduled_time_that_slipped_into_the_past_is_not_uploaded(self):
        i = self.video()
        core.update(i["id"], schedule={"date": "2020-01-01", "time": "10:00", "tz": "UTC"})
        with self.assertRaises(ValueError):
            core.upload_one(i["id"], self.fake([]))

    def test_privacy_override_by_youtube_is_reported(self):
        i = self.video()
        r = core.upload_one(i["id"], self.fake([], privacy="private"))
        self.assertIn("audit", r["note"])

    def test_upload_many_continues_after_a_failure(self):
        a, b = self.video("a.mp4"), self.video("b.mp4")
        calls = []
        def up(path, body, progress):
            calls.append(path.name)
            if path.name == "a.mp4":
                raise RuntimeError("x")
            return {"id": "z", "status": {"privacyStatus": "public"}}
        core.upload_many([a["id"], b["id"]], up)
        self.assertEqual(calls, ["a.mp4", "b.mp4"])
        self.assertEqual((core.get(a["id"])["status"], core.get(b["id"])["status"]), ("error", "posted"))


class TestSettings(Base):
    def test_defaults_and_validation(self):
        self.assertEqual(core.settings()["timezone"], "UTC")
        self.assertEqual(core.save_settings({"timezone": "Asia/Kolkata", "default_tags": "a, #b"})["default_tags"], ["a", "b"])
        with self.assertRaises(ValueError):
            core.save_settings({"timezone": "Nowhere/City"})
        with self.assertRaises(ValueError):
            core.save_settings({"privacy": "secret"})


if __name__ == "__main__":
    unittest.main()
