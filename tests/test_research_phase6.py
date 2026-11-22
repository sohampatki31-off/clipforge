"""Phase 6 tests: horizon snapshots, own-clip state, measured-clip analysis, outlier and sample-size gates, gated playbook apply."""
import copy, datetime, json, unittest
from pathlib import Path
from unittest import mock

import clipforge.research as research
from clipforge.research import cache, feedback, playbook
from test_research_phase1 import Base

UTC = datetime.timezone.utc
PUB = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def at(hours):
    return PUB + datetime.timedelta(hours=hours)


class FakeOwn:
    """videos().list for own clips: items[id] = (privacy, views)."""
    def __init__(self, items):
        self.items, self.calls = items, []

    def videos(self):
        svc = self

        class L:
            def list(self_, **kw):
                svc.calls.append(kw)
                out = []
                for i in kw["id"].split(","):
                    if i in svc.items:
                        priv, views = svc.items[i]
                        out.append({"id": i, "snippet": {"publishedAt": PUB.strftime("%Y-%m-%dT%H:%M:%SZ")},
                                    "status": {"privacyStatus": priv},
                                    "statistics": {"viewCount": str(views), "likeCount": str(views // 20), "commentCount": "2"}})
                return type("R", (), {"execute": lambda s: {"items": out}})()
        return L()


def clip(i, **kw):
    c = {"id": f"clip{i}", "youtube_id": f"yt{i}", "title": f"Title {i}", "title_formula": "plain_label", "hook_type": "reaction",
         "playbook_version": "2026-11-21T00:00:00Z", "exploration": False, "duration": 30,
         "source": {"title": "S", "channel": "C"}, "hashtags": ["#GTA6"], "tags": ["gta 6"], "score": 0.5}
    c.update(kw)
    return c


def rec(i, views, formula="plain_label", hook="reaction", pv="2026-11-21T00:00:00Z", expl=False, hz="72h"):
    return {"clip_id": f"c{i}", "youtube_id": f"y{i}", "published_at": "2026-11-10T12:00:00Z", "playbook_version": pv,
            "title_formula": formula, "hook_type": hook, "exploration": expl,
            "horizons": {hz: {"t": "2026-11-13T12:00:00Z", "age_h": 72, "late_h": 0, "views": views, "likes": 0, "comments": 0}}}


class TestAdvance(unittest.TestCase):
    def new(self):
        return {"published_at": PUB.strftime("%Y-%m-%dT%H:%M:%SZ"), "horizons": {}}

    def stats(self, v=100):
        return {"views": v, "likes": 5, "comments": 1}

    def test_nothing_due_before_one_hour(self):
        r = self.new()
        self.assertEqual(feedback.advance(r, self.stats(), at(0.5)), [])
        self.assertEqual(r["horizons"], {})

    def test_horizons_recorded_in_order_as_time_passes(self):
        r = self.new()
        self.assertEqual(feedback.advance(r, self.stats(), at(1.2)), ["1h"])
        self.assertEqual(feedback.advance(r, self.stats(), at(6.5)), ["6h"])
        self.assertEqual(feedback.advance(r, self.stats(), at(25)), ["24h"])
        self.assertEqual(feedback.advance(r, self.stats(), at(74)), ["72h"])
        self.assertEqual(feedback.advance(r, self.stats(), at(170)), ["7d"])
        self.assertEqual(feedback.advance(r, self.stats(), at(725)), ["30d"])
        self.assertEqual(list(r["horizons"]), ["1h", "6h", "24h", "72h", "7d", "30d"])
        self.assertTrue(all(not v.get("missed") for v in r["horizons"].values()))

    def test_late_observation_marks_early_horizons_missed(self):
        r = self.new()
        done = feedback.advance(r, self.stats(), at(100))                # first look at 100h
        self.assertEqual(done, ["1h", "6h", "24h", "72h"])
        self.assertTrue(all(r["horizons"][h].get("missed") for h in ("1h", "6h", "24h")))
        self.assertFalse(r["horizons"]["72h"].get("missed"))              # 28h late <= 36h tolerance
        self.assertEqual(r["horizons"]["72h"]["age_h"], 100)

    def test_tolerance(self):
        self.assertEqual([feedback.tolerance(h) for h in (1, 6, 24, 72, 168, 720)], [0.5, 3, 12, 36, 84, 360])

    def test_recorded_horizon_is_never_overwritten(self):
        r = self.new()
        feedback.advance(r, self.stats(100), at(1.1))
        feedback.advance(r, self.stats(999), at(1.4))
        self.assertEqual(r["horizons"]["1h"]["views"], 100)


class TestRefresh(Base):
    def run_refresh(self, items, now, clips=None, **kw):
        svc = FakeOwn(items)
        c = self.client(svc, **kw)
        return feedback.refresh(c, clips if clips is not None else [clip(1), clip(2)], now), svc

    def state(self):
        return cache.read_json(research.DIR / "own_clips.json")

    def test_records_metadata_choices_and_first_horizon(self):
        s, svc = self.run_refresh({"yt1": ("public", 40), "yt2": ("public", 10)}, at(1.1))
        st = self.state()
        self.assertEqual((s["live"], s["calls"]), (2, 1))
        r = st["yt1"]
        self.assertEqual((r["clip_id"], r["playbook_version"], r["title_formula"], r["hook_type"]), ("clip1", "2026-11-21T00:00:00Z", "plain_label", "reaction"))
        self.assertEqual(r["horizons"]["1h"]["views"], 40)
        self.assertEqual(r["hashtags"], ["#GTA6"])
        self.assertEqual(s["recorded"], {"clip1": ["1h"], "clip2": ["1h"]})

    def test_one_call_for_up_to_50_clips_and_uses_own_part(self):
        clips = [clip(i) for i in range(60)]
        items = {f"yt{i}": ("public", i) for i in range(60)}
        s, svc = self.run_refresh(items, at(1.1), clips)
        self.assertEqual([len(c["id"].split(",")) for c in svc.calls], [50, 10])
        self.assertEqual(svc.calls[0]["part"], "snippet,statistics,status")
        self.assertEqual(s["calls"], 2)

    def test_scheduled_or_private_clips_do_not_start_the_clock(self):
        s, _ = self.run_refresh({"yt1": ("private", 0), "yt2": ("public", 5)}, at(2))
        st = self.state()
        self.assertNotIn("yt1", st)
        self.assertIn("yt2", st)
        self.assertEqual((s["not_public"], s["live"]), (1, 1))

    def test_deleted_clip_counted_missing(self):
        s, _ = self.run_refresh({"yt1": ("public", 5)}, at(2))
        self.assertEqual(s["missing"], 1)

    def test_clips_without_youtube_id_ignored(self):
        s, svc = self.run_refresh({}, at(2), [{"id": "x", "title": "t"}])
        self.assertEqual(svc.calls, [])
        self.assertEqual(s["clips_with_youtube_id"], 0)

    def test_every_observation_is_appended_but_horizon_only_once(self):
        self.run_refresh({"yt1": ("public", 40)}, at(1.1), [clip(1)])
        self.set_cfg(own_cache_minutes=0)
        self.run_refresh({"yt1": ("public", 55)}, at(1.3), [clip(1)])
        lines = (research.DIR / "own_snapshots.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(self.state()["yt1"]["horizons"]["1h"]["views"], 40)

    def test_state_keeps_first_seen_metadata_when_clip_is_edited_later(self):
        self.run_refresh({"yt1": ("public", 40)}, at(1.1), [clip(1)])
        self.set_cfg(own_cache_minutes=0)
        self.run_refresh({"yt1": ("public", 60)}, at(6.2), [clip(1, title="Edited later", title_formula="question")])
        r = self.state()["yt1"]
        self.assertEqual((r["title"], r["title_formula"]), ("Title 1", "plain_label"))
        self.assertEqual(r["horizons"]["6h"]["views"], 60)

    def test_pre_playbook_clip_has_no_version(self):
        self.run_refresh({"yt1": ("public", 4)}, at(1.1), [clip(1, playbook_version=None, title_formula=None, exploration=None)])
        self.assertIsNone(self.state()["yt1"]["playbook_version"])

    def test_dry_run_zero_calls_no_writes(self):
        class Boom:
            def __getattr__(self, n):
                raise AssertionError("network touched")
        s = feedback.refresh(self.client(Boom(), dry_run=True), [clip(1), clip(2)], at(2))
        self.assertEqual((s["would_call"], s["would_cost_units"]), (1, 1))
        self.assertFalse((research.DIR / "own_clips.json").exists())
        self.assertFalse((research.DIR / "own_snapshots.jsonl").exists())

    def test_quota_units_recorded_as_one_per_call(self):
        self.run_refresh({"yt1": ("public", 4)}, at(1.1))
        from clipforge.research import quota
        self.assertEqual(quota.Ledger().today()["units"], 1)


class TestAnalyze(unittest.TestCase):
    def state(self, recs):
        return {r["youtube_id"]: r for r in recs}

    def test_empty(self):
        a = feedback.analyze({})
        self.assertEqual((a["measured_clips"], a["proposals"]), (0, []))

    def test_only_recorded_horizon_counts_as_measured(self):
        r = [rec(1, 100), rec(2, 100, hz="24h")]
        r.append({**rec(3, 5), "horizons": {"72h": {"missed": True, "late_h": 50}}})
        self.assertEqual(feedback.analyze(self.state(r))["measured_clips"], 1)

    def test_pattern_with_five_examples_can_propose_even_below_twenty_clips(self):
        recs = [rec(i, 5000 + i * 100, formula="belief_reversal") for i in range(5)]
        recs += [rec(10 + i, 40 + i, formula="plain_label") for i in range(5)]
        a = feedback.analyze(self.state(recs))
        self.assertLess(a["measured_clips"], 20)
        prop = {(p["value"], p["action"]) for p in a["proposals"]}
        self.assertEqual(prop, {("belief_reversal", "promote"), ("plain_label", "demote")})

    def test_below_five_examples_is_insufficient(self):
        recs = [rec(i, 9000, formula="belief_reversal") for i in range(4)] + [rec(10 + i, 10) for i in range(10)]
        a = feedback.analyze(self.state(recs))
        row = next(p for p in a["patterns"] if p["value"] == "belief_reversal")
        self.assertEqual(row["verdict"], "insufficient")
        self.assertNotIn("belief_reversal", [p["value"] for p in a["proposals"]])

    def test_one_viral_outlier_never_drives_a_proposal(self):
        recs = [rec(0, 500_000, formula="belief_reversal")] + [rec(i, 30, formula="belief_reversal") for i in range(1, 5)]
        recs += [rec(10 + i, 30 + i, formula="plain_label") for i in range(6)]
        a = feedback.analyze(self.state(recs))
        row = next(p for p in a["patterns"] if p["value"] == "belief_reversal")
        self.assertTrue(row["outlier_dominated"])
        self.assertEqual(row["verdict"], "outlier_dominated")
        self.assertNotIn("belief_reversal", [p["value"] for p in a["proposals"]])

    def test_median_not_mean(self):
        # group median is low even though one clip is huge -> not promoted
        recs = [rec(0, 900_000, formula="f")] + [rec(i, 20, formula="f") for i in range(1, 6)] + [rec(10 + i, 25, formula="g") for i in range(6)]
        a = feedback.analyze(self.state(recs))
        self.assertEqual(next(p for p in a["patterns"] if p["value"] == "f")["verdict"], "outlier_dominated")

    def test_neutral_difference(self):
        recs = [rec(i, 100 + i, formula="a") for i in range(5)] + [rec(10 + i, 105 + i, formula="b") for i in range(5)]
        a = feedback.analyze(self.state(recs))
        self.assertTrue(all(p["verdict"] == "neutral" for p in a["patterns"] if p["key"] == "title_formula"))

    def test_arms_and_exploration_split(self):
        recs = [rec(i, 100, expl=True) for i in range(3)] + [rec(10 + i, 400, expl=False) for i in range(3)] + \
               [rec(20 + i, 10, pv=None, expl=None) for i in range(3)]
        arms = feedback.analyze(self.state(recs))["arms"]
        self.assertEqual((arms["exploration"]["n"], arms["exploit"]["n"], arms["baseline"]["n"], arms["playbook"]["n"]), (3, 3, 3, 6))
        self.assertGreater(arms["exploit"]["median_views"], arms["exploration"]["median_views"])

    def test_exploration_never_becomes_a_playbook_proposal(self):
        recs = [rec(i, 9000, expl=True) for i in range(6)] + [rec(10 + i, 10, expl=False) for i in range(6)]
        a = feedback.analyze(self.state(recs))
        self.assertTrue(all(p["key"] != "exploration" for p in a["proposals"]))

    def test_thresholds_come_from_config(self):
        recs = [rec(i, 5000, formula="x") for i in range(3)] + [rec(10 + i, 10, formula="y") for i in range(3)]
        with mock.patch.object(research, "cfg", lambda: {**research.DEFAULTS, "feedback_min_pattern": 3}):
            self.assertTrue(feedback.analyze(self.state(recs))["proposals"])
        self.assertEqual(feedback.analyze(self.state(recs))["proposals"], [])


class TestApply(Base):
    def setUp(self):
        super().setUp()
        self.out = Path(self.tmp.name) / "pb" / "playbook.json"
        self.set_cfg(playbook_path=str(self.out))
        base = copy.deepcopy(playbook.DEFAULT_PLAYBOOK)
        base["playbook_version"] = "2026-11-01T00:00:00Z"
        playbook.write(base)

    def analysis(self, *props):
        return {"horizon": "72h", "measured_clips": 24, "proposals": list(props)}

    def test_refuses_without_proposals(self):
        out = feedback.apply(self.analysis())
        self.assertFalse(out["applied"])
        self.assertEqual(playbook.version(playbook.load()[0]), "2026-11-01T00:00:00Z")

    def test_promote_adds_rule_with_evidence_and_keeps_history(self):
        now = datetime.datetime(2026, 11, 25, tzinfo=UTC)
        out = feedback.apply(self.analysis({"key": "title_formula", "value": "did_not_expect", "action": "promote", "n": 6, "diff_vs_rest": 1.2}), now)
        pb, src = playbook.load()
        self.assertEqual((out["applied"], src), (True, "file"))
        r = next(r for r in pb["title_formulas"] if r["id"] == "title.did_not_expect")
        self.assertEqual(r["own_evidence"]["n"], 6)
        self.assertEqual(pb["playbook_version"], "2026-11-25T00:00:00Z")
        self.assertEqual(pb["own_feedback"]["measured_clips"], 24)
        self.assertEqual(playbook.validate(pb), [])
        self.assertEqual(len(list((self.out.parent / "history").glob("*.json"))), 1)

    def test_demote_removes_rule_and_adds_ban(self):
        out = feedback.apply(self.analysis({"key": "title_formula", "value": "reaction_when", "action": "demote", "n": 7, "diff_vs_rest": -0.9}))
        pb, _ = playbook.load()
        self.assertNotIn("title.reaction_when", [r["id"] for r in pb["title_formulas"]])
        self.assertTrue(any("reaction_when" in b and "our channel" in b for b in pb["metadata_bans"]))

    def test_demoting_everything_keeps_a_valid_playbook(self):
        props = [{"key": "title_formula", "value": v, "action": "demote", "n": 5, "diff_vs_rest": -1.0}
                 for v in ("event_then_consequence", "reaction_when", "belief_reversal", "challenge_question")]
        feedback.apply(self.analysis(*props))
        pb, src = playbook.load()
        self.assertEqual(src, "file")
        self.assertTrue(pb["title_formulas"])

    def test_hook_promote_and_demote(self):
        feedback.apply(self.analysis({"key": "hook_type", "value": "question", "action": "promote", "n": 5, "diff_vs_rest": 0.8},
                                     {"key": "hook_type", "value": "reaction", "action": "demote", "n": 5, "diff_vs_rest": -0.8}))
        ids = [r["id"] for r in playbook.load()[0]["hook_patterns"]]
        self.assertIn("hook.question", ids)
        self.assertNotIn("hook.reaction", ids)

    def test_apply_is_logged(self):
        feedback.apply(self.analysis({"key": "hook_type", "value": "question", "action": "promote", "n": 5, "diff_vs_rest": 0.8}))
        line = json.loads((research.DIR / "experiments.jsonl").read_text().splitlines()[-1])
        self.assertEqual(line["type"], "playbook_update")
        self.assertEqual(line["measured_clips"], 24)

    def test_run_dry_run_applies_nothing(self):
        recs = {f"y{i}": rec(i, 5000, formula="belief_reversal") for i in range(5)}
        recs.update({f"y{10 + i}": rec(10 + i, 20, formula="plain_label") for i in range(5)})
        cache.write_json(research.DIR / "own_clips.json", recs)
        out = feedback.run(do_apply=True, dry_run=True)
        self.assertTrue(out["apply"]["would_apply"])
        self.assertEqual(playbook.version(playbook.load()[0]), "2026-11-01T00:00:00Z")
        out = feedback.run(do_apply=True)
        self.assertTrue(out["apply"]["applied"])

    def test_feedback_makes_no_api_or_model_calls(self):
        cache.write_json(research.DIR / "own_clips.json", {f"y{i}": rec(i, 100) for i in range(3)})
        with mock.patch("clipforge.ai.text_json", side_effect=AssertionError("model")), \
                mock.patch("clipforge.youtube._yt", side_effect=AssertionError("youtube")):
            feedback.run(do_apply=True)


if __name__ == "__main__":
    unittest.main()
