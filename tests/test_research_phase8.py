"""Phase 8 tests: scheduler decisions, job runner, dashboard API. No network; the scheduler stays off unless configured."""
import datetime, json, unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

import clipforge.research as research
from clipforge.research import api, cache, schedule
from test_research_phase1 import Base

UTC = datetime.timezone.utc


def local(y, mo, d, h, mi=0):
    return datetime.datetime(y, mo, d, h, mi).astimezone()          # an aware time at that LOCAL wall-clock moment


def iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


SUN = local(2026, 11, 22, 5)        # a Sunday, 05:00
MON = local(2026, 11, 23, 5)
SCHED = {"scheduled": True}


def _n(i):
    return int("".join(ch for ch in i if ch.isdigit()) or 0)


class Fake:
    """search / videos / channels for the whole job pipeline."""
    def __init__(self):
        self.calls = []

    def search(self):
        return self._svc("search")

    def videos(self):
        return self._svc("videos")

    def channels(self):
        return self._svc("channels")

    def _svc(self, name):
        me = self

        class L:
            def list(self_, **kw):
                me.calls.append(name)
                if name == "search":
                    items = [{"id": {"videoId": f"v{i}"}, "snippet": {"channelId": f"c{i % 3}", "channelTitle": "t", "title": f"Clip {i} about a chase",
                                                                       "publishedAt": "2026-11-01T10:00:00Z"}} for i in range(6)]
                elif name == "videos":
                    items = [{"id": i, "snippet": {"channelId": f"c{_n(i) % 3}", "title": f"Clip {_n(i)} about a chase",
                                                   "publishedAt": "2026-11-01T10:00:00Z", "tags": ["gta 6"], "liveBroadcastContent": "none"},
                              "contentDetails": {"duration": "PT30S"}, "statistics": {"viewCount": str(100 * (_n(i) + 1))},
                              "status": {"privacyStatus": "public"}} for i in kw["id"].split(",")]
                else:
                    items = [{"id": i, "snippet": {"title": i}, "statistics": {"subscriberCount": "1000"}} for i in kw["id"].split(",")]
                return type("R", (), {"execute": lambda s: {"items": items}})()
        return L()


class TestDue(unittest.TestCase):
    def test_off_by_default(self):
        self.assertEqual(schedule.due({}, SUN, {**research.DEFAULTS}), [])
        self.assertFalse(research.DEFAULTS["scheduled"])
        self.assertFalse(research.DEFAULTS["auto_playbook"])

    def c(self, **kw):
        return {**research.DEFAULTS, **SCHED, **kw}

    def test_first_run_refreshes_own_clips(self):
        self.assertIn("own_refresh", schedule.due({}, MON.replace(hour=1), self.c()))

    def test_own_refresh_interval(self):
        st = {"own_refresh": {"at": iso(MON - datetime.timedelta(minutes=30))}, "daily": {"at": iso(MON)}}
        self.assertEqual(schedule.due(st, MON, self.c()), [])
        st["own_refresh"]["at"] = iso(MON - datetime.timedelta(minutes=61))
        self.assertEqual(schedule.due(st, MON, self.c()), ["own_refresh"])

    def test_daily_after_its_hour_once_per_day(self):
        st = {"own_refresh": {"at": iso(MON)}}
        self.assertEqual(schedule.due(st, local(2026, 11, 23, 2), self.c()), [])
        self.assertEqual(schedule.due(st, MON, self.c()), ["daily"])
        st["daily"] = {"at": iso(MON)}
        self.assertEqual(schedule.due(st, MON + datetime.timedelta(hours=5), self.c(own_refresh_minutes=9999)), [])
        self.assertEqual(schedule.due(st, MON + datetime.timedelta(days=1), self.c(own_refresh_minutes=9999)), ["daily"])

    def test_weekly_on_its_weekday_replaces_daily(self):
        st = {"own_refresh": {"at": iso(SUN)}}
        self.assertEqual(schedule.due(st, SUN, self.c()), ["weekly"])
        st["weekly"] = {"at": iso(SUN)}
        self.assertEqual(schedule.due(st, SUN + datetime.timedelta(hours=3), self.c(own_refresh_minutes=9999)), [])

    def test_weekly_counts_as_the_days_research(self):
        st = {"own_refresh": {"at": iso(SUN)}, "weekly": {"at": iso(SUN)}}
        self.assertEqual(schedule.due(st, SUN + datetime.timedelta(hours=2), self.c(own_refresh_minutes=9999)), [])


class TestEstimate(unittest.TestCase):
    def test_conservative_costs(self):
        c = research.DEFAULTS
        self.assertEqual(schedule.estimate("weekly", c), {"search_calls": 30, "units": 3035})
        self.assertEqual(schedule.estimate("daily", c), {"search_calls": 10, "units": 1035})
        self.assertEqual(schedule.estimate("own_refresh", c, 120), {"search_calls": 0, "units": 3})
        self.assertEqual(schedule.estimate("analyze", c), {"search_calls": 0, "units": 0})


class TestRunJob(Base):
    def test_unknown_job_and_disabled(self):
        self.assertIn("error", schedule.run_job("nope"))
        self.set_cfg(enabled=False)
        self.assertIn("error", schedule.run_job("daily"))

    def test_not_connected(self):
        with mock.patch("clipforge.youtube.authed", return_value=False):
            self.assertIn("not connected", schedule.run_job("daily")["error"])

    def test_dry_run_makes_no_calls_and_writes_nothing(self):
        with mock.patch("clipforge.youtube._yt", side_effect=AssertionError("youtube")):
            out = schedule.run_job("weekly", dry_run=True)
        self.assertEqual(out["steps"]["discover"]["would_cost_units"], 3000)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_daily_pipeline_end_to_end_with_fake_service(self):
        self.set_cfg(report_path=str(Path(self.tmp.name) / "report.md"), daily_queries=2, daily_units_cap=10_000)
        out = schedule.run_job("daily", service=Fake())
        s = out["steps"]
        self.assertEqual(s["discover"]["searches_run"], 2)
        self.assertEqual(s["enrich"]["videos_updated"], 6)
        for k in ("score", "analyze", "report"):
            self.assertIn(k, s)
        self.assertNotIn("playbook", s)                                   # never automatic unless asked
        self.assertTrue((Path(self.tmp.name) / "report.md").exists())
        st = schedule.state()["daily"]
        self.assertTrue(st["ok"])
        self.assertIsNone(schedule.running())

    def test_auto_playbook_only_when_enabled(self):
        self.set_cfg(report_path=str(Path(self.tmp.name) / "r.md"), daily_queries=1, auto_playbook=True, playbook_path=str(Path(self.tmp.name) / "pb.json"))
        self.assertIn("playbook", schedule.run_job("daily", service=Fake())["steps"])

    def test_analyze_job_needs_no_service(self):
        self.set_cfg(report_path=str(Path(self.tmp.name) / "r.md"))
        with mock.patch("clipforge.youtube._yt", side_effect=AssertionError("youtube")):
            out = schedule.run_job("analyze")
        self.assertIn("analyze", out["steps"])

    def test_own_refresh_job(self):
        clips = [{"id": "c1", "youtube_id": "yt1", "title": "t"}]
        with mock.patch("clipforge.store.all_clips", return_value=clips):
            out = schedule.run_job("own_refresh", service=Fake())
        self.assertEqual(out["steps"]["own_refresh"]["clips_with_youtube_id"], 1)

    def test_failure_is_recorded_and_lock_released(self):
        with mock.patch("clipforge.research.collector.discover", side_effect=RuntimeError("boom")):
            out = schedule.run_job("daily", service=Fake())
        self.assertIn("boom", out["error"])
        st = schedule.state()["daily"]
        self.assertFalse(st["ok"])
        self.assertIn("boom", st["error"])
        self.assertIsNone(schedule.running())
        self.assertNotIn("error", schedule.run_job("analyze"))

    def test_one_job_at_a_time(self):
        self.assertTrue(schedule._lock.acquire(blocking=False))
        try:
            schedule._running["job"] = "weekly"
            self.assertIn("already running" if False else "another research job", schedule.run_job("analyze")["error"])
        finally:
            schedule._running["job"] = None
            schedule._lock.release()

    def test_tick_runs_only_due_jobs(self):
        self.set_cfg(scheduled=True)
        with mock.patch.object(schedule, "run_job") as rj:
            ran = schedule.tick(MON)
        self.assertIn("own_refresh", ran)
        self.assertEqual([c.args[0] for c in rj.call_args_list], ran)
        self.set_cfg(scheduled=False)
        with mock.patch.object(schedule, "run_job") as rj:
            self.assertEqual(schedule.tick(MON), [])
        rj.assert_not_called()


class TestApi(Base):
    def test_status_shape_and_no_secrets(self):
        d = api.status()
        for k in ("enabled", "scheduled", "quota", "playbook", "analysis", "data", "feedback", "jobs", "running", "report"):
            self.assertIn(k, d)
        self.assertEqual(d["playbook"]["source"], "builtin:missing")
        self.assertEqual(set(d["jobs"]), set(schedule.JOBS))
        blob = json.dumps(d).lower()
        for bad in ("api_key", "token", "secret", "password"):
            self.assertNotIn(bad, blob)

    def test_status_reflects_data(self):
        cache.write_json(research.DIR / "videos.json", {"a": {}, "b": {}})
        cache.write_json(research.DIR / "own_clips.json", {})
        self.assertEqual(api.status()["data"]["videos"], 2)

    def test_run_validation(self):
        with self.assertRaises(HTTPException) as e:
            api.run("nope")
        self.assertEqual(e.exception.status_code, 400)
        with self.assertRaises(HTTPException) as e:
            api.run("weekly")                                              # spends quota: needs confirm
        self.assertEqual(e.exception.status_code, 400)
        self.assertIn("confirm=true", e.exception.detail)

    def test_dry_run_endpoint_needs_no_confirm_and_makes_no_calls(self):
        with mock.patch("clipforge.youtube._yt", side_effect=AssertionError("youtube")):
            out = api.run("daily", dry_run=True)
        self.assertTrue(out["dry_run"])

    def test_paid_run_starts_in_background_when_confirmed(self):
        with mock.patch("clipforge.research.api.threading.Thread") as th:
            self.assertEqual(api.run("daily", confirm=True), {"started": "daily"})
        th.return_value.start.assert_called_once()

    def test_busy_returns_409(self):
        with mock.patch.object(schedule, "running", return_value="weekly"):
            with self.assertRaises(HTTPException) as e:
                api.run("daily", confirm=True)
        self.assertEqual(e.exception.status_code, 409)

    def test_report_endpoint(self):
        self.set_cfg(report_path=str(Path(self.tmp.name) / "r.md"))
        with self.assertRaises(HTTPException) as e:
            api.get_report()
        self.assertEqual(e.exception.status_code, 404)
        (Path(self.tmp.name) / "r.md").write_text("# hi", encoding="utf-8")
        self.assertEqual(api.get_report(), "# hi")

    def test_server_mounts_router_and_starts_scheduler(self):
        import clipforge.server as s
        src = Path(s.__file__).read_text(encoding="utf-8")
        self.assertIn("app.include_router(research_api.router)", src)
        self.assertIn("research_schedule.start()", src)
        self.assertIn("/api/research/run", s.app.openapi()["paths"])

    def test_dashboard_has_research_tab(self):
        html = (Path(research.__file__).parent.parent / "web" / "index.html").read_text(encoding="utf-8")
        for needle in ('href="#research"', 'id="t-research"', "function resLoad", "if(n==='research')resLoad()", "confirm=true"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
