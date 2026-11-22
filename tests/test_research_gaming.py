"""General-gaming pack: plan shape, separation from the GTA analysis, weekly schedule gate, report. No network."""
import datetime, unittest
from clipforge.research import cache, gaming, patterns, query_packs, schedule
import clipforge.research as research
from test_research_phase1 import Base

UTC = datetime.timezone.utc


def vid(i, pack, title="t #gaming"):
    return {"id": i, "title": title, "description": "", "channel_title": "c", "duration_s": 30.0, "tags": [],
            "queries": [{"q": "q", "order": "date", "pack": pack, "at": "x"}]}


class TestGamingPack(Base):
    def test_plan_is_dated_and_tagged(self):
        specs = query_packs.plan("gaming", datetime.datetime(2026, 11, 25, tzinfo=UTC))
        self.assertEqual([s["q"] for s in specs], query_packs.GAMING_QUERIES)
        self.assertTrue(all(s["pack"] == "gaming" and s["order"] == "date" and s["published_after"] for s in specs))
        self.assertEqual(len(query_packs.plan("gaming", max_calls=3)), 3)

    def test_gtaq_unchanged(self):
        self.assertEqual(len(query_packs.QUERIES), 30)
        self.assertFalse(set(query_packs.GAMING_QUERIES) & set(query_packs.QUERIES))

    def test_gta_analysis_ignores_gaming_only_videos(self):
        videos = {"a": vid("a", "gaming"), "b": vid("b", "weekly"),
                  "c": {**vid("c", "gaming"), "queries": [vid("c", "gaming")["queries"][0], vid("c", "weekly")["queries"][0]]}}
        res = {k: {"status": "winner"} for k in videos}
        self.assertEqual(sorted(patterns.without_gaming_only(res, videos)), ["b", "c"])   # found by a GTA query too: kept

    def test_due_only_when_enabled_on_the_day_once_a_week(self):
        wed = datetime.datetime(2026, 11, 25, 12, 0).astimezone()            # a Wednesday, local noon
        mon = datetime.datetime(2026, 11, 23, 12, 0).astimezone()
        on = {**research.DEFAULTS, "scheduled": True, "gaming_scheduled": True}
        self.assertIn("gaming", schedule.due({}, wed.astimezone(UTC), on))
        self.assertNotIn("gaming", schedule.due({}, mon.astimezone(UTC), on))
        self.assertNotIn("gaming", schedule.due({}, wed.astimezone(UTC), {**on, "gaming_scheduled": False}))
        done = {"gaming": {"at": wed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}}
        self.assertNotIn("gaming", schedule.due(done, wed.astimezone(UTC), on))

    def test_report_ranks_scored_gaming_videos(self):
        d = research.DIR
        cache.write_json(d / "videos.json", {"a": vid("a", "gaming", "big #gaming #fail"), "b": vid("b", "gaming"), "x": vid("x", "weekly")})
        cache.write_json(d / "scores.json", {
            "a": {"status": "winner", "views": 900, "views_per_hour": 50, "breakout_score": 80, "age_hours": 24},
            "b": {"status": "loser", "views": 5, "views_per_hour": 0.2, "breakout_score": 10, "age_hours": 24},
            "x": {"status": "winner", "views": 1, "views_per_hour": 1, "breakout_score": 99, "age_hours": 1}})
        rows, agg = gaming.top(5)
        self.assertEqual([r["id"] for r in rows], ["a", "b"])                   # the GTA video is not in the gaming report
        self.assertEqual(rows[0]["hashtags"], ["#gaming", "#fail"])
        self.assertEqual(agg["winners"], 1)
        self.assertTrue(gaming.write().read_text(encoding="utf-8").startswith("# General gaming"))


if __name__ == "__main__":
    unittest.main()
