"""Phase 2 tests: enrichment parsing/budgeting, snapshots, Shorts filtering, cohorts, channel-relative scoring,
subscriber normalisation, winner/loser selection. No network."""
import datetime, math, tempfile, unittest
from pathlib import Path
from unittest import mock

import clipforge.research as research
from clipforge.research import cache, collector, quota, scoring, youtube_client
import synthetic
from test_research_phase1 import Base, FakeError

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


class FakeYT:
    """videos().list / channels().list over canned items; counts calls per endpoint."""
    def __init__(self, vitems=None, citems=None):
        self.v, self.c, self.calls = vitems or {}, citems or {}, []

    def videos(self):
        return self._req("videos", self.v)

    def channels(self):
        return self._req("channels", self.c)

    def _req(self, name, store):
        svc = self

        class L:
            def list(self_, **kw):
                svc.calls.append((name, kw))
                ids = kw["id"].split(",")
                return type("R", (), {"execute": lambda s: {"items": [store[i] for i in ids if i in store]}})()
        return L()


def vitem(vid, ch="c1", dur="PT30S", views="1000", likes="40", comments="3", **kw):
    st = {"viewCount": views}
    if likes is not None:
        st["likeCount"] = likes
    if comments is not None:
        st["commentCount"] = comments
    return {"id": vid, "snippet": {"channelId": ch, "channelTitle": ch, "title": f"title {vid}", "description": "d",
                                   "publishedAt": "2026-11-19T00:00:00Z", "tags": ["gta 6"], "categoryId": "20",
                                   "liveBroadcastContent": "none", "thumbnails": {"high": {"url": "u"}}},
            "contentDetails": {"duration": dur}, "statistics": st,
            "status": {"privacyStatus": "public", "madeForKids": False, "embeddable": True, "publicStatsViewable": True},
            **kw}


def citem(cid, subs="12300", hidden=False):
    return {"id": cid, "snippet": {"title": cid, "country": "US", "publishedAt": "2020-01-01T00:00:00Z"},
            "statistics": {"subscriberCount": subs, "hiddenSubscriberCount": hidden, "viewCount": "999", "videoCount": "50"},
            "contentDetails": {"relatedPlaylists": {"uploads": "UU" + cid}}}


def seed(ids, ch="c1"):
    v = {i: {"id": i, "channel_id": ch, "title": f"t {i}", "published_at": "2026-11-19T00:00:00Z", "details": False,
             "queries": [], "first_seen": "2026-11-20T00:00:00Z"} for i in ids}
    cache.write_json(research.DIR / "videos.json", v)


class TestEnrich(Base):
    def test_parse_and_shorts_filter(self):
        svc = FakeYT({"short": vitem("short", dur="PT45S"), "long": vitem("long", dur="PT4M10S"),
                      "edge": vitem("edge", dur="PT10S"), "live": vitem("live", dur="P0D")},
                     {"c1": citem("c1")})
        seed(["short", "long", "edge", "live"])
        s = collector.enrich(self.client(svc), now=NOW)
        v = cache.read_json(research.DIR / "videos.json")
        self.assertEqual([v[k]["short_like"] for k in ("short", "long", "edge", "live")], [True, False, True, False])
        self.assertIsNone(v["live"]["duration_s"])
        self.assertEqual(v["short"]["views"], 1000)
        self.assertEqual(v["short"]["tags"], ["gta 6"])
        self.assertEqual((s["videos_updated"], s["channels_updated"]), (4, 1))

    def test_hidden_stats_are_none_not_zero(self):
        svc = FakeYT({"a": vitem("a", likes=None, comments=None)}, {"c1": citem("c1", hidden=True)})
        seed(["a"])
        collector.enrich(self.client(svc), now=NOW)
        v = cache.read_json(research.DIR / "videos.json")["a"]
        ch = cache.read_json(research.DIR / "channels.json")["c1"]
        self.assertIsNone(v["likes"])
        self.assertIsNone(v["comments"])
        self.assertIsNone(ch["subscribers"])
        self.assertTrue(ch["hidden_subs"] and ch["subs_rounded"])

    def test_missing_videos_marked_removed(self):
        seed(["a", "b"])
        s = collector.enrich(self.client(FakeYT({"a": vitem("a")}, {"c1": citem("c1")})), now=NOW)
        v = cache.read_json(research.DIR / "videos.json")
        self.assertTrue(v["b"]["removed"])
        self.assertNotIn("removed", v["a"])
        self.assertEqual(s["videos_missing"], 1)

    def test_batches_of_50_and_call_cap(self):
        self.set_cfg(max_video_detail_calls_per_run=2, daily_units_cap=10_000)
        ids = [f"v{i:03d}" for i in range(120)]
        svc = FakeYT({i: vitem(i) for i in ids}, {"c1": citem("c1")})
        seed(ids)
        s = collector.enrich(self.client(svc), limit=800, now=NOW)
        vcalls = [c for c in svc.calls if c[0] == "videos"]
        self.assertEqual(len(vcalls), 2)
        self.assertEqual([len(c[1]["id"].split(",")) for c in vcalls], [50, 50])
        self.assertEqual(s["videos_requested"], 100)

    def test_limit_respected(self):
        ids = [f"v{i:03d}" for i in range(30)]
        svc = FakeYT({i: vitem(i) for i in ids}, {"c1": citem("c1")})
        seed(ids)
        self.assertEqual(collector.enrich(self.client(svc), limit=10, now=NOW)["videos_requested"], 10)

    def test_snapshot_written_with_subscribers(self):
        seed(["a"])
        collector.enrich(self.client(FakeYT({"a": vitem("a", views="777")}, {"c1": citem("c1", subs="5000")})), now=NOW)
        lines = (research.DIR / "snapshots.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        import json
        s = json.loads(lines[0])
        self.assertEqual((s["video_id"], s["views"], s["subs"]), ("a", 777, 5000))

    def test_second_run_refreshes_after_cache_expiry_and_appends_snapshot(self):
        seed(["a"])
        svc = FakeYT({"a": vitem("a", views="100")}, {"c1": citem("c1")})
        collector.enrich(self.client(svc), now=NOW)
        self.set_cfg(stats_cache_hours=0)                   # expire the cache
        svc.v["a"] = vitem("a", views="300")
        collector.enrich(self.client(svc), now=NOW + datetime.timedelta(hours=7))
        self.assertEqual(len((research.DIR / "snapshots.jsonl").read_text().splitlines()), 2)

    def test_dry_run_zero_calls_and_no_writes(self):
        seed(["a", "b"])
        before = (research.DIR / "videos.json").read_text()

        class Boom:
            def __getattr__(self, n):
                raise AssertionError("network touched")
        s = collector.enrich(self.client(Boom(), dry_run=True), now=NOW)
        self.assertEqual(s["would_call"], 2)                 # 1 videos.list + 1 channels.list
        self.assertEqual(s["would_cost_units"], 2)
        self.assertEqual((research.DIR / "videos.json").read_text(), before)
        self.assertFalse((research.DIR / "snapshots.jsonl").exists())

    def test_quota_stop_is_clean(self):
        self.set_cfg(daily_units_cap=1)
        seed(["a"])
        s = collector.enrich(self.client(FakeYT({"a": vitem("a")}, {"c1": citem("c1")})), now=NOW)
        self.assertEqual(s["videos_updated"], 1)
        self.assertIn("units cap", s["stopped"])


class TestMath(unittest.TestCase):
    def test_age_floor_and_buckets(self):
        self.assertAlmostEqual(scoring.age_hours("2026-11-21T11:59:00Z", synthetic.OBSERVED), 1 / 6)
        self.assertAlmostEqual(scoring.age_hours("2026-11-20T12:00:00Z", synthetic.OBSERVED), 24)
        b = scoring.age_bucket
        self.assertEqual([b(5), b(6), b(7), b(24), b(25), b(72), b(100), b(168), b(500), b(1000)],
                         ["0-6h", "0-6h", "6-24h", "6-24h", "1-3d", "1-3d", "3-7d", "3-7d", "7-30d", "30d+"])

    def test_duration_buckets_and_sub_bands(self):
        d = scoring.duration_bucket
        self.assertEqual([d(10), d(20), d(21), d(40), d(41), d(90), d(91), d(180)],
                         ["10-20s", "10-20s", "21-40s", "21-40s", "41-90s", "41-90s", "91-180s", "91-180s"])
        s = scoring.sub_band
        self.assertEqual([s(9_999), s(10_000), s(99_999), s(100_000), s(1_000_000), s(1_000_001), s(None)],
                         ["<10k", "<10k", "10k-100k", "10k-100k", "100k-1M", "100k-1M", ">1M"][:4] + ["100k-1M", ">1M", "unknown"])

    def test_percentile_ties_are_midrank(self):
        self.assertEqual(scoring.percentile(5, [5, 5, 5, 5]), 50.0)
        self.assertEqual(scoring.percentile(10, [1, 2, 3, 10]), 87.5)
        self.assertEqual(scoring.percentile(1, [1, 2, 3, 10]), 12.5)

    def test_subscriber_normalisation_floor_of_100(self):
        v = {"views": 1000, "likes": 10, "comments": 1, "published_at": "2026-11-19T12:00:00Z"}
        small = scoring.base_metrics(v, 5, synthetic.OBSERVED)       # 5 subs counts as 100
        floor = scoring.base_metrics(v, 100, synthetic.OBSERVED)
        self.assertEqual(small["views_per_subscriber"], floor["views_per_subscriber"])
        self.assertAlmostEqual(floor["subscriber_efficiency"], math.log1p(1000) - 0.6 * math.log1p(100))
        self.assertGreater(floor["subscriber_efficiency"], scoring.base_metrics(v, 1_000_000, synthetic.OBSERVED)["subscriber_efficiency"])

    def test_metric_formulas(self):
        v = {"views": 3600, "likes": 360, "comments": 36, "published_at": "2026-11-20T12:00:00Z"}   # 24h old
        m = scoring.base_metrics(v, 10_000, synthetic.OBSERVED)
        self.assertAlmostEqual(m["views_per_hour"], 150)
        self.assertAlmostEqual(m["log_velocity"], math.log1p(3600) / math.sqrt(24))
        self.assertAlmostEqual(m["like_rate"], 0.1)
        self.assertAlmostEqual(m["engagement_rate"], 0.11)

    def test_snapshot_rate_prefers_last_two(self):
        snaps = [{"t": "2026-11-20T00:00:00Z", "views": 100}, {"t": "2026-11-21T00:00:00Z", "views": 1000},
                 {"t": "2026-11-21T10:00:00Z", "views": 1500}]
        self.assertAlmostEqual(scoring.snapshot_rate(snaps), 50.0)
        self.assertIsNone(scoring.snapshot_rate(snaps[:1]))
        self.assertIsNone(scoring.snapshot_rate([{"t": "a", "views": None}, {"t": "b", "views": None}]))


class TestScoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.videos, cls.channels = synthetic.dataset()
        cls.res = scoring.score_all(cls.videos, cls.channels, [], synthetic.OBSERVED)

    def test_dataset_is_big_enough(self):
        self.assertGreaterEqual(len(self.videos), 20)

    def test_exclusions(self):
        why = {k: r["reason"] for k, r in self.res.items() if r["status"] == "excluded"}
        self.assertEqual(why, {"long": "not_short_length", "gone": "removed_or_private", "dupe": "duplicate",
                               "live": "live", "nostats": "stats_hidden"})

    def test_duplicate_keeps_first_seen(self):
        self.assertNotEqual(self.res["big3"]["status"], "excluded")

    def test_small_channel_overperformer_beats_big_channel_steady_videos(self):
        r = self.res
        self.assertEqual(r["sm_win"]["status"], "winner")
        self.assertGreater(r["sm_win"]["breakout_score"], r["big5"]["breakout_score"])
        self.assertGreater(r["sm_win"]["subscriber_efficiency"], r["big_out"]["subscriber_efficiency"])

    def test_raw_views_alone_do_not_decide(self):
        # big_out has the most views but sm_win is far more efficient for its size
        self.assertGreater(self.res["big_out"]["views"], self.res["sm_win"]["views"])
        self.assertGreater(self.res["sm_win"]["components"]["subscriber_efficiency"],
                           self.res["big_out"]["components"]["subscriber_efficiency"])

    def test_big_channel_breakout_has_positive_lift_and_baseline_from_its_own_history(self):
        r = self.res["big_out"]
        self.assertIn(r["lift_basis"], ("channel", "channel_bucket"))
        self.assertGreater(r["channel_lift"], 1.5)
        self.assertGreater(r["lift_z"], 0)       # z is measured against the whole cohort, whose spread is wide
        self.assertEqual(self.res["big_out"]["status"], "winner")

    def test_channels_under_eight_videos_use_subscriber_band(self):
        self.assertEqual(self.res["mid0"]["lift_basis"], "subscriber_band")

    def test_duds_are_losers(self):
        for k in ("dud0", "dud1", "dud2"):
            self.assertEqual(self.res[k]["status"], "loser", k)
            self.assertLessEqual(self.res[k]["breakout_score"], 30)

    def test_young_video_is_provisional_never_winner_or_loser(self):
        self.assertEqual(self.res["young"]["status"], "provisional")
        self.assertEqual(self.res["young"]["age_bucket"], "0-6h")

    def test_immature_between_6_and_48h(self):
        vs, ch = synthetic.dataset()
        vs["mid0"]["published_at"] = "2026-11-20T12:00:00Z"        # 24h old
        self.assertEqual(scoring.score_all(vs, ch, [], synthetic.OBSERVED)["mid0"]["status"], "immature")

    def test_low_view_videos_skip_engagement_components(self):
        c = self.res["dud0"]["components"]
        self.assertFalse(set(scoring.ENGAGEMENT_KEYS) & set(c))
        self.assertIn("log_velocity", c)

    def test_scores_in_range_and_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(scoring.WEIGHTS.values()), 1.0)
        for r in self.res.values():
            if r["status"] != "excluded":
                self.assertTrue(0 <= r["breakout_score"] <= 100)

    def test_cohort_widens_when_small(self):
        r = self.res["a0"]
        self.assertGreaterEqual(r["cohort_size"], scoring.MIN_COHORT)

    def test_hidden_subscribers_flagged(self):
        r = self.res["hid0"]
        self.assertFalse(r["subs_known"])
        self.assertEqual(r["sub_band"], "unknown")

    def test_snapshot_rate_overrides_views_per_hour(self):
        snaps = [{"video_id": "mid1", "t": "2026-11-21T00:00:00Z", "views": 1000},
                 {"video_id": "mid1", "t": "2026-11-21T10:00:00Z", "views": 2000}]
        r = scoring.score_all(self.videos, self.channels, snaps, synthetic.OBSERVED)["mid1"]
        self.assertAlmostEqual(r["views_per_hour"], 100.0)
        self.assertAlmostEqual(r["snapshot_views_per_hour"], 100.0)

    def test_min_views_guard_on_winners(self):
        vs, ch = synthetic.dataset()
        for k in ("dud0", "dud1", "dud2"):
            self.assertNotEqual(scoring.score_all(vs, ch, [], synthetic.OBSERVED)[k]["status"], "winner")


class TestScoreOnDisk(Base):
    def test_load_and_score_writes_atomically(self):
        v, ch = synthetic.dataset()
        cache.write_json(research.DIR / "videos.json", v)
        cache.write_json(research.DIR / "channels.json", ch)
        res = scoring.load_and_score(now=NOW)
        self.assertEqual(cache.read_json(research.DIR / "scores.json").keys(), res.keys())
        counts = scoring.summarize(res)
        self.assertEqual(counts["excluded:duplicate"], 1)
        self.assertGreaterEqual(counts["winner"], 2)
        self.assertEqual(sorted(f.name for f in Path(self.tmp.name).iterdir() if f.suffix == ".tmp"), [])


if __name__ == "__main__":
    unittest.main()
