"""Phase 3 tests: formula/feature extraction, matched cohorts, hashtag/tag lift, support rules, no competitor text stored,
LLM output cleaning, report writing. No network."""
import json, unittest
from pathlib import Path
from unittest import mock

import clipforge.research as research
from clipforge.research import cache, patterns, prompts, report
from test_research_phase1 import Base


def vid(i, ch, title, desc="", tags=(), pub="2026-11-18T13:00:00Z"):
    return {"id": i, "channel_id": ch, "title": title, "description": desc, "tags": list(tags), "published_at": pub, "queries": [{"q": "GTA 6 clips"}]}


def sc(i, status, dur="21-40s", age="3-7d", score=None):
    return {"id": i, "status": status, "age_bucket": age, "duration_bucket": dur,
            "breakout_score": score if score is not None else (90 if status == "winner" else 10)}


def corpus():
    v, r = {}, {}
    for n in range(8):                                            # winners: 4 channels, reversal titles, relevant hashtags
        i = f"w{n}"
        v[i] = vid(i, f"cw{n % 4}", f"He thought the cops were gone... then this happened {n}",
                   "Wild chase. #GTA6 #PoliceChase #GTA6Gameplay", ["gta 6", "police chase", f"own brand {n % 4}"])
        r[i] = sc(i, "winner")
    for n in range(8):                                            # losers: plain labels, generic hashtags
        i = f"l{n}"
        v[i] = vid(i, f"cl{n % 4}", f"GTA 6 insane moment {n}", "subscribe https://x.example #Shorts #fyp #viral", ["gta 6"],
                   pub="2026-11-18T01:00:00Z")
        r[i] = sc(i, "loser")
    v["w_alone"] = vid("w_alone", "cz", "A winner with no peers", "#GTA6")      # its cohort has no loser -> dropped
    r["w_alone"] = sc("w_alone", "winner", dur="91-180s")
    v["mid"] = vid("mid", "cm", "Middle video")
    r["mid"] = sc("mid", "middle")
    v["ex"] = vid("ex", "cm", "Excluded")
    r["ex"] = {"id": "ex", "status": "excluded", "reason": "duplicate"}
    return v, r


class TestFeatures(unittest.TestCase):
    def test_hashtags_lowercased_and_unique_forms(self):
        self.assertEqual(patterns.hashtags("Wow #GTA6 and #Police_Chase #gta6"), ["#gta6", "#police_chase", "#gta6"])
        self.assertEqual(patterns.hashtags(None), [])

    def test_formula_classification(self):
        f = patterns.formula_of
        self.assertEqual(f("He thought he was safe... then the cops arrived"), "belief_reversal")
        self.assertEqual(f("Nobody expected this to happen"), "did_not_expect")
        self.assertEqual(f("One mistake turned into a disaster"), "one_mistake_payoff")
        self.assertEqual(f("This mechanic changes everything"), "changes_everything")
        self.assertEqual(f("Streamer reaction when the helicopter lands"), "reaction_when")
        self.assertEqual(f("Escaped the cops... then crashed"), "event_then_consequence")
        self.assertEqual(f("Can I survive 6 stars"), "challenge_question")
        self.assertEqual(f("Is this real?"), "question")
        self.assertEqual(f("Hidden detail you missed"), "hidden_secret")
        self.assertEqual(f("GTA 6 insane moment"), "plain_label")

    def test_title_features(self):
        t = patterns.title_features("GTA 6: LUCIA Escaped The Cops... Then THIS!!")
        self.assertEqual(t["first_word"], "lucia")
        self.assertTrue(t["ellipsis"] and t["gta6"])
        self.assertEqual(t["exclaim"], 2)
        self.assertGreater(t["caps_ratio"], 0.4)
        self.assertIn("lucia", t["entities"])
        self.assertIn("escaped", t["event_verbs"])
        self.assertEqual(t["curiosity_gap"], "reversal")

    def test_curiosity_gap_types(self):
        g = patterns.curiosity_gap
        self.assertEqual([g("a... then b"), g("really?"), g("you won't believe this"), g("plain")],
                         ["reversal", "question", "withheld", "none"])


class TestAnalyze(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v, cls.r = corpus()
        cls.an = patterns.analyze(cls.r, cls.v, {"research_timezone": "Asia/Kolkata"})

    def row(self, table, label):
        return next(x for x in self.an[table] if x["label"] == label) if table in self.an else None

    def test_matched_cohorts_only(self):
        s = self.an["sample"]
        self.assertEqual((s["matched_winners"], s["matched_losers"], s["dropped_unmatched"]), (8, 8, 1))
        self.assertEqual(s["channels"], 8)
        self.assertEqual((s["scored"], s["excluded"]), (18, 1))

    def test_formula_lift_and_finding_kind(self):
        r = next(x for x in self.an["title"]["formulas"] if x["label"] == "belief_reversal")
        self.assertEqual((r["winners"], r["losers"], r["kind"], r["direction"]), (8, 0, "finding", "favours_winners"))
        self.assertEqual(r["lift"], round((9 / 10) / (1 / 10), 2))
        plain = next(x for x in self.an["title"]["formulas"] if x["label"] == "plain_label")
        self.assertEqual(plain["direction"], "favours_losers")

    def test_hypothesis_when_support_is_thin(self):
        v, r = corpus()
        for i in ("w0", "w1", "w2", "w3", "w4", "w5", "w6"):          # leave only one reversal winner
            v[i]["title"] = "GTA 6 plain " + i
        an = patterns.analyze(r, v, {})
        row = next(x for x in an["title"]["formulas"] if x["label"] == "belief_reversal")
        self.assertEqual(row["kind"], "hypothesis")

    def test_support_needs_three_channels(self):
        v, r = corpus()
        for n in range(8):
            v[f"w{n}"]["channel_id"] = "one_channel"
        row = next(x for x in patterns.analyze(r, v, {})["title"]["formulas"] if x["label"] == "belief_reversal")
        self.assertEqual((row["videos"], row["channels"], row["kind"]), (8, 1, "hypothesis"))

    def test_hashtags_generic_and_relevant_flags(self):
        h = {x["label"]: x for x in self.an["hashtags"]}
        self.assertTrue(h["#shorts"]["generic"] and not h["#shorts"]["relevant"])
        self.assertTrue(h["#gta6"]["relevant"] and not h["#gta6"]["generic"])
        self.assertEqual(h["#gta6"]["direction"], "favours_winners")
        self.assertEqual(h["#fyp"]["direction"], "favours_losers")
        self.assertEqual(self.an["hashtag_count"]["winner_median"], 3)

    def test_single_channel_tags_are_excluded(self):
        labels = {x["label"] for x in self.an["tags"]}
        self.assertIn("gta 6", labels)
        self.assertIn("police chase", labels)
        self.assertFalse(any(l.startswith("own brand") for l in labels))      # each used by 2 videos on 1 channel

    def test_duration_and_timing_tables(self):
        d = {x["label"]: x for x in self.an["duration"]}
        self.assertEqual(d["21-40s"]["winners"], 8)
        t = {x["label"]: x for x in self.an["publish_time"]}
        self.assertEqual(t["16-20h"]["winners"], 8)          # 13:00Z = 18:30 IST
        self.assertEqual(t["04-08h"]["losers"], 8)           # 01:00Z = 06:30 IST

    def test_confidence_levels(self):
        self.assertEqual(self.an["confidence"], "low")      # only 8 winners per side
        self.assertEqual(patterns.confidence(3, 3, 2), "low")
        self.assertEqual(patterns.confidence(30, 30, 10), "high")
        self.assertEqual(patterns.confidence(100, 5, 20), "low")

    def test_description_link_rate(self):
        link = {x["label"]: x for x in self.an["description"]["has_link"]}
        self.assertEqual(link["link"]["losers"], 8)
        self.assertEqual(link["no_link"]["winners"], 8)

    def test_repetition_rate(self):
        self.assertGreater(self.an["title"]["repetition_rate"], 0.9)

    def test_no_competitor_text_in_output(self):
        blob = json.dumps(self.an)
        for v in self.v.values():
            self.assertNotIn(v["title"], blob)
        self.assertIn("w0", blob)                             # evidence is by ID


class TestPrompts(unittest.TestCase):
    def test_samples_and_prompt(self):
        v, r = corpus()
        smp = prompts.samples(r, v, n=3)
        self.assertEqual((len(smp["winners"]), len(smp["losers"])), (3, 3))
        p = prompts.build(patterns.analyze(r, v, {}), smp)
        self.assertIn("Compare winners only with losers from the same cohort", p)
        self.assertIn("Never repeat them", p)

    def test_clean_drops_strings_that_copy_titles(self):
        v, r = corpus()
        smp = prompts.samples(r, v)
        out = {"title_formulas": [{"formula": "He thought [belief]... then [reversal]"},
                                  {"formula": "He thought the cops were gone... then this happened 3"}],
               "avoid": ["GTA 6 insane moment 2", "clickbait claims"], "note": "keep"}
        cleaned, removed = prompts.clean(out, smp)
        self.assertEqual(removed, 2)
        self.assertEqual(cleaned["avoid"], ["clickbait claims"])
        self.assertEqual(cleaned["note"], "keep")
        self.assertEqual(cleaned["title_formulas"][0]["formula"], "He thought [belief]... then [reversal]")
        self.assertIsNone(cleaned["title_formulas"][1]["formula"])

    def test_valid(self):
        self.assertTrue(prompts.valid({"title_formulas": []}))
        self.assertFalse(prompts.valid({"x": 1}))
        self.assertFalse(prompts.valid([1]))


class TestRunAndReport(Base):
    def seed(self):
        v, r = corpus()
        cache.write_json(research.DIR / "videos.json", v)
        cache.write_json(research.DIR / "scores.json", r)

    def test_run_writes_analysis_atomically(self):
        self.seed()
        an = patterns.run()
        self.assertEqual(cache.read_json(research.DIR / "analysis.json")["sample"], an["sample"])
        self.assertEqual([f for f in Path(self.tmp.name).iterdir() if f.suffix == ".tmp"], [])

    def test_llm_dry_run_makes_no_call(self):
        self.seed()
        patterns.run()
        with mock.patch("clipforge.ai.text_json", side_effect=AssertionError("called")):
            out = patterns.run_llm(dry_run=True)
        self.assertEqual((out["dry_run"], out["would_call"]), (True, 1))
        self.assertGreater(out["approx_tokens"], 100)

    def test_llm_skipped_without_data(self):
        cache.write_json(research.DIR / "videos.json", {})
        cache.write_json(research.DIR / "scores.json", {})
        patterns.run()
        with mock.patch("clipforge.ai.text_json", side_effect=AssertionError("called")):
            self.assertIn("skipped", patterns.run_llm())

    def test_llm_result_is_cleaned_and_saved(self):
        self.seed()
        patterns.run()
        reply = {"winner_vs_loser": ["reversal titles lead"], "title_formulas": [{"formula": "GTA 6 insane moment 1", "kind": "finding"},
                                                                                {"formula": "[event]... then [twist]", "kind": "hypothesis"}]}
        with mock.patch("clipforge.ai.text_json", return_value=reply) as m:
            out = patterns.run_llm()
        self.assertEqual(m.call_args.kwargs["tag"], "research")
        self.assertEqual((out["ok"], out["copied_strings_removed"]), (True, 1))
        saved = cache.read_json(research.DIR / "llm_analysis.json")
        self.assertEqual([f["formula"] for f in saved["result"]["title_formulas"]], [None, "[event]... then [twist]"])
        self.assertTrue(saved["model_version"])

    def test_llm_failure_keeps_deterministic_analysis(self):
        self.seed()
        an = patterns.run()
        with mock.patch("clipforge.ai.text_json", side_effect=RuntimeError("429 rate limited")):
            out = patterns.run_llm()
        self.assertIn("429", out["error"])
        self.assertFalse((research.DIR / "llm_analysis.json").exists())
        self.assertEqual(cache.read_json(research.DIR / "analysis.json")["sample"], an["sample"])

    def test_llm_garbage_json_rejected(self):
        self.seed()
        patterns.run()
        with mock.patch("clipforge.ai.text_json", return_value={"oops": 1}):
            self.assertIn("error", patterns.run_llm())

    def test_report_written_with_sections_and_hypothesis_note(self):
        self.seed()
        patterns.run()
        out = Path(self.tmp.name) / "latest_report.md"
        self.set_cfg(report_path=str(out))
        p = report.write()
        text = p.read_text(encoding="utf-8")
        self.assertEqual(p, out)
        for h in ("## Title formulas", "## Hashtags", "## Tags", "## Duration (hypothesis)", "belief_reversal", "hypothesis"):
            self.assertIn(h, text)
        self.assertNotIn("He thought the cops", text)
        self.assertEqual([f for f in Path(self.tmp.name).iterdir() if f.suffix == ".tmp"], [])

    def test_report_without_analysis_returns_none(self):
        self.assertIsNone(report.write())


if __name__ == "__main__":
    unittest.main()
