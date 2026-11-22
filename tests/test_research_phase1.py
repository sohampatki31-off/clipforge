"""Phase 1 tests: duration parsing, query packs, response cache, quota ledger/budgeting, dedupe, dry run. No network.
Run: .venv\\Scripts\\python.exe -m unittest discover -s tests -v"""
import datetime, tempfile, unittest
from pathlib import Path
from unittest import mock

import clipforge.research as research
from clipforge.research import cache, collector, query_packs, quota, youtube_client

UTC = datetime.timezone.utc


class Resp:
    def __init__(self, status):
        self.status = status


class FakeError(Exception):
    def __init__(self, msg, status=403):
        super().__init__(msg)
        self.resp = Resp(status)


class FakeService:
    """Mimics service.search().list(**kw).execute(); `pages` maps query text -> list of (videoId, channelId)."""
    def __init__(self, pages=None, error=None):
        self.pages, self.error, self.calls = pages or {}, error, []

    def search(self):
        return self

    def list(self, **kw):
        self.calls.append(kw)
        svc = self

        class Req:
            def execute(self_inner):
                if svc.error:
                    raise svc.error
                items = [{"id": {"videoId": v}, "snippet": {"channelId": c, "channelTitle": c, "title": f"t {v}",
                                                            "publishedAt": "2026-11-20T10:00:00Z"}}
                         for v, c in svc.pages.get(kw["q"], [])]
                return {"items": items}
        return Req()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(research, "DIR", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        # every path the code can write to defaults to the temp folder, so tests never touch the real data/research files
        self._over = {"report_path": str(Path(self.tmp.name) / "latest_report.md"),
                      "playbook_path": str(Path(self.tmp.name) / "playbook.json")}
        self.set_cfg()

    def set_cfg(self, **over):
        self._over.update(over)
        c = {**research.DEFAULTS, **self._over}
        p = mock.patch.object(research, "cfg", lambda: c)
        p.start()
        self.addCleanup(p.stop)

    def client(self, svc, **kw):
        return youtube_client.Client(service=svc, **kw)


class TestDuration(unittest.TestCase):
    def test_parse(self):
        f = youtube_client.parse_iso_duration
        self.assertEqual(f("PT45S"), 45)
        self.assertEqual(f("PT1M5S"), 65)
        self.assertEqual(f("PT3M"), 180)
        self.assertEqual(f("PT1H2M3S"), 3723)
        self.assertEqual(f("P1DT1S"), 86401)
        self.assertIsNone(f("P0D"))
        self.assertIsNone(f(""))
        self.assertIsNone(f("garbage"))


class TestPacks(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    def test_weekly_has_30_queries_then_evergreen(self):
        full = query_packs.plan("weekly", self.NOW)
        self.assertEqual(len(query_packs.QUERIES), 30)
        self.assertEqual(len(set(query_packs.QUERIES)), 30)
        self.assertEqual([s["order"] for s in full[:30]], ["date"] * 30)
        self.assertTrue(all(s["order"] == "relevance" for s in full[30:]))
        self.assertTrue(all(s["pack"] == "weekly" for s in full))

    def test_call_cap_drops_evergreen_first(self):
        capped = query_packs.plan("weekly", self.NOW, max_calls=30)
        self.assertEqual(len(capped), 30)
        self.assertTrue(all(s["order"] == "date" for s in capped))

    def test_daily_rotates(self):
        a = [s["q"] for s in query_packs.plan("daily", self.NOW, daily_queries=10)]
        b = [s["q"] for s in query_packs.plan("daily", self.NOW + datetime.timedelta(days=1), daily_queries=10)]
        self.assertEqual(len(a), 10)
        self.assertNotEqual(a, b)

    def test_unknown_pack(self):
        with self.assertRaises(ValueError):
            query_packs.plan("monthly")


class TestPacificDay(unittest.TestCase):
    def test_winter_and_summer_boundaries(self):
        d = lambda *a: quota.pacific_day(datetime.datetime(*a, tzinfo=UTC))
        self.assertEqual(d(2026, 11, 21, 7, 59), "2026-11-20")     # PST = UTC-8
        self.assertEqual(d(2026, 11, 21, 8, 0), "2026-11-21")
        self.assertEqual(d(2026, 7, 1, 6, 59), "2026-06-30")       # PDT = UTC-7
        self.assertEqual(d(2026, 7, 1, 7, 0), "2026-07-01")

    def test_manual_fallback_matches(self):
        with mock.patch.dict("sys.modules", {"zoneinfo": None}):
            self.assertEqual(quota.pacific_day(datetime.datetime(2026, 11, 21, 7, 59, tzinfo=UTC)), "2026-11-20")
            self.assertEqual(quota.pacific_day(datetime.datetime(2026, 7, 1, 6, 59, tzinfo=UTC)), "2026-06-30")


class TestCacheAndQuota(Base):
    def test_second_identical_search_is_cached(self):
        svc = FakeService({"gta 6": [("v1", "c1")]})
        c = self.client(svc)
        c.search("gta 6")
        c.search("gta 6")
        self.assertEqual(len(svc.calls), 1)
        self.assertEqual(c.stats["cache_hits"], 1)
        led = quota.Ledger().today()
        self.assertEqual(led["searches"], 1)
        self.assertEqual(led["units"], 100)          # conservative search cost
        self.assertEqual(led["cache_hits"], 1)

    def test_search_cost_is_configurable(self):
        self.set_cfg(search_unit_cost=1)
        self.client(FakeService()).search("x")
        self.assertEqual(quota.Ledger().today()["units"], 1)

    def test_search_cap_blocks_before_network(self):
        self.set_cfg(daily_search_cap=2, daily_units_cap=10_000)
        svc = FakeService()
        c = self.client(svc)
        c.search("a"); c.search("b")
        with self.assertRaises(quota.QuotaExceeded):
            c.search("c")
        self.assertEqual(len(svc.calls), 2)

    def test_units_cap_blocks(self):
        self.set_cfg(daily_search_cap=50, daily_units_cap=250)      # 2 searches fit (200), a third (300) does not
        c = self.client(FakeService())
        c.search("a"); c.search("b")
        with self.assertRaises(quota.QuotaExceeded):
            c.search("c")

    def test_absolute_ceiling_wins_over_config(self):
        self.set_cfg(daily_search_cap=500)
        self.assertEqual(quota.Ledger().limits()["searches"], 80)

    def test_quota_exceeded_response_blocks_the_day(self):
        c = self.client(FakeService(error=FakeError("quotaExceeded: The request cannot be completed")))
        with self.assertRaises(quota.QuotaExceeded):
            c.search("a")
        self.assertTrue(quota.Ledger().today()["blocked"])
        with self.assertRaises(quota.QuotaExceeded):
            self.client(FakeService()).search("b")

    def test_failed_call_is_not_billed_locally(self):
        c = self.client(FakeService(error=FakeError("bad request", 400)))
        with self.assertRaises(FakeError):
            c.search("a")
        self.assertEqual(quota.Ledger().today()["units"], 0)

    def test_atomic_write_leaves_no_temp_files(self):
        p = Path(self.tmp.name) / "x.json"
        cache.write_json(p, {"a": 1})
        cache.write_json(p, {"a": 2})
        self.assertEqual(cache.read_json(p), {"a": 2})
        self.assertEqual([f.name for f in Path(self.tmp.name).iterdir()], ["x.json"])


class TestDiscover(Base):
    NOW = datetime.datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    def test_dedupe_and_query_sources(self):
        svc = FakeService({"GTA 6 shorts": [("v1", "c1"), ("v2", "c2")], "GTA 6 clips": [("v2", "c2"), ("v3", "c1")]})
        s = collector.discover(self.client(svc), "weekly", max_search_calls=2, now=self.NOW)
        v = cache.read_json(research.DIR / "videos.json")
        self.assertEqual(sorted(v), ["v1", "v2", "v3"])
        self.assertEqual({q["q"] for q in v["v2"]["queries"]}, {"GTA 6 shorts", "GTA 6 clips"})
        self.assertEqual((s["new_videos"], s["seen_again"], s["searches_run"]), (3, 1, 2))
        self.assertTrue(v["v1"]["raw_path"].startswith("cache/search-"))

    def test_rerun_uses_cache_and_adds_nothing(self):
        svc = FakeService({"GTA 6 shorts": [("v1", "c1")]})
        collector.discover(self.client(svc), "weekly", max_search_calls=1, now=self.NOW)
        s = collector.discover(self.client(svc), "weekly", max_search_calls=1, now=self.NOW)
        self.assertEqual(len(svc.calls), 1)
        self.assertEqual((s["cache_hits"], s["searches_run"], s["new_videos"]), (1, 0, 0))

    def test_search_parameters(self):
        svc = FakeService()
        collector.discover(self.client(svc), "weekly", max_search_calls=1, now=self.NOW)
        kw = svc.calls[0]
        for k, want in {"part": "snippet", "type": "video", "maxResults": 50, "order": "date", "videoDuration": "short",
                        "regionCode": "US", "relevanceLanguage": "en", "safeSearch": "none"}.items():
            self.assertEqual(kw[k], want)
        self.assertEqual(kw["publishedAfter"], "2026-10-22T12:00:00Z")

    def test_stops_cleanly_at_cap_and_keeps_results(self):
        self.set_cfg(daily_search_cap=1)
        svc = FakeService({"GTA 6 shorts": [("v1", "c1")]})
        s = collector.discover(self.client(svc), "weekly", max_search_calls=3, now=self.NOW)
        self.assertIn("search cap", s["stopped"])
        self.assertEqual(sorted(cache.read_json(research.DIR / "videos.json")), ["v1"])

    def test_dry_run_makes_zero_calls_and_writes_nothing(self):
        class Boom:
            def __getattr__(self, n):
                raise AssertionError("network touched during dry run")
        c = self.client(Boom(), dry_run=True)
        s = collector.discover(c, "weekly", max_search_calls=30, now=self.NOW)
        self.assertEqual(s["would_call"], 30)
        self.assertEqual(s["would_cost_units"], 3000)
        self.assertEqual(c.stats["network"], 0)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])      # no cache, no ledger, no videos.json

    def test_dry_run_reports_cache_hits_without_billing(self):
        collector.discover(self.client(FakeService()), "weekly", max_search_calls=1, now=self.NOW)
        before = quota.Ledger().today()
        c = self.client(FakeService(), dry_run=True)
        s = collector.discover(c, "weekly", max_search_calls=2, now=self.NOW)
        self.assertEqual((s["cache_hits"], s["would_call"]), (1, 1))
        self.assertEqual(quota.Ledger().today(), before)


if __name__ == "__main__":
    unittest.main()
