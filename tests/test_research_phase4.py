"""Phase 4 tests: playbook build, validation, atomic write with history, invalid-playbook fallback, version recording."""
import copy, datetime, json, unittest
from pathlib import Path
from unittest import mock

import clipforge.research as research
from clipforge.research import cache, patterns, playbook
from test_research_phase1 import Base
from test_research_phase3 import corpus

NOW = datetime.datetime(2026, 11, 21, 0, 0, tzinfo=datetime.timezone.utc)


def an():
    v, r = corpus()
    a = patterns.analyze(r, v, {"research_timezone": "Asia/Kolkata"})
    a["analyzed_at"] = "2026-11-21T00:00:00Z"
    return a


def llm():
    return {"model_version": "test-model", "copied_strings_removed": 0,
            "result": {"title_formulas": [{"formula": "[event]... then [twist]", "kind": "finding", "confidence": "high", "evidence_ids": ["w1"]},
                                          {"formula": None}, {"formula": "  "}],
                       "avoid": ["clickbait claims", 7], "description_structure": "Two plain sentences then hashtags."}}


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.pb = playbook.build(an(), llm(), NOW)

    def test_valid_and_has_spec_fields(self):
        self.assertEqual(playbook.validate(self.pb), [])
        for k in ("schema_version", "playbook_version", "scope", "sample", "confidence", "title_formulas", "hook_patterns",
                  "hashtag_rules", "tag_rules", "description_template", "duration_guidance", "publish_time_hypotheses",
                  "metadata_bans", "source_video_ids", "evidence", "model_version"):
            self.assertIn(k, self.pb)
        self.assertEqual(self.pb["playbook_version"], "2026-11-21T00:00:00Z")
        self.assertEqual(self.pb["scope"], "gta6_shorts")
        self.assertEqual(self.pb["model_version"], "test-model")

    def test_sample_counts(self):
        self.assertEqual(self.pb["sample"], {"query_count": 1, "video_count": 18, "winner_count": 8, "loser_count": 8})

    def test_winning_formula_becomes_abstract_template(self):
        r = self.pb["title_formulas"][0]
        self.assertEqual(r["text"], "He thought [belief]... then [reversal]")
        self.assertEqual((r["kind"], r["support"]), ("finding", {"videos": 8, "channels": 4}))
        self.assertEqual(r["confidence"], "low")                 # overall confidence is low (8 winners)
        self.assertTrue(r["evidence_ids"])

    def test_model_formulas_merged_and_junk_dropped(self):
        model = [r for r in self.pb["title_formulas"] if r.get("source") == "model"]
        self.assertEqual([r["text"] for r in model], ["[event]... then [twist]"])
        self.assertEqual((model[0]["confidence"], model[0]["kind"]), ("low", "hypothesis"))     # model claimed finding/high: ignored
        self.assertIn("clickbait claims", self.pb["metadata_bans"])
        self.assertNotIn(7, self.pb["metadata_bans"])
        self.assertEqual(self.pb["description_note"], "Two plain sentences then hashtags.")

    def test_loser_formula_becomes_a_ban(self):
        self.assertTrue(any("plain_label" in b for b in self.pb["metadata_bans"]))
        self.assertFalse(any(r["id"] == "title.plain_label" for r in self.pb["title_formulas"]))

    def test_generic_hashtags_not_candidates(self):
        c = [h.lower() for h in self.pb["hashtag_candidates"]]
        self.assertEqual(c[0], "#gta6")
        self.assertIn("#policechase", c)
        for bad in ("#shorts", "#fyp", "#viral"):
            self.assertNotIn(bad, c)
        self.assertLessEqual(len(c), 10)

    def test_tag_candidates_exclude_single_channel_tags(self):
        self.assertIn("police chase", self.pb["tag_candidates"])
        self.assertFalse(any("own brand" in t for t in self.pb["tag_candidates"]))

    def test_timing_and_duration_stay_hypotheses(self):
        for r in self.pb["publish_time_hypotheses"] + self.pb["duration_guidance"]:
            self.assertEqual(r["kind"], "hypothesis")
        self.assertTrue(self.pb["publish_time_hypotheses"])

    def test_evidence_ids_are_ids_not_titles(self):
        blob = json.dumps(self.pb)
        self.assertNotIn("He thought the cops were gone", blob)
        self.assertIn("w0", self.pb["source_video_ids"] + [i for e in self.pb["evidence"] for i in e["video_ids"]])
        self.assertLessEqual(len(self.pb["source_video_ids"]), playbook.MAX_EVIDENCE_IDS)

    def test_bans_include_spec_rules_without_duplicates(self):
        bans = self.pb["metadata_bans"]
        self.assertEqual(len(bans), len({b.lower() for b in bans}))
        self.assertTrue(any("Insane Moment" in b for b in bans))
        self.assertTrue(any("leaked" in b for b in bans))

    def test_build_does_not_mutate_default(self):
        before = copy.deepcopy(playbook.DEFAULT_PLAYBOOK)
        playbook.build(an(), llm(), NOW)
        self.assertEqual(playbook.DEFAULT_PLAYBOOK, before)

    def test_default_is_valid(self):
        self.assertEqual(playbook.validate(playbook.DEFAULT_PLAYBOOK), [])


class TestValidate(unittest.TestCase):
    def pb(self):
        return copy.deepcopy(playbook.DEFAULT_PLAYBOOK)

    def bad(self, mutate, needle):
        p = self.pb()
        mutate(p)
        errs = playbook.validate(p)
        self.assertTrue(any(needle in e for e in errs), errs)

    def test_rejections(self):
        self.bad(lambda p: p.pop("metadata_bans"), "metadata_bans")
        self.bad(lambda p: p.update(metadata_bans=[]), "metadata_bans")
        self.bad(lambda p: p.update(schema_version=2), "schema_version")
        self.bad(lambda p: p.update(confidence="certain"), "confidence")
        self.bad(lambda p: p.update(playbook_version="yesterday"), "ISO")
        self.bad(lambda p: p["sample"].update(winner_count=-1), "winner_count")
        self.bad(lambda p: p["title_formulas"].append({"text": "x", "kind": "proven"}), "kind")
        self.bad(lambda p: p["title_formulas"].append({"text": " ", "kind": "finding"}), "text")
        self.bad(lambda p: p["limits"].update(hashtags_max=8), "3-5")
        self.bad(lambda p: p["limits"].update(hashtags_min=1), "3-5")
        self.bad(lambda p: p["limits"].update(tags_max=30), "5-10")
        self.bad(lambda p: p["limits"].update(tags_min=2), "5-10")
        self.bad(lambda p: p["limits"].update(similarity_threshold=0.1), "similarity")
        self.bad(lambda p: p["limits"].pop("tags_min"), "limits")
        self.bad(lambda p: p.update(hashtag_candidates=["GTA6"]), "#Tag")
        self.bad(lambda p: p.update(hashtag_candidates=["#a b"]), "#Tag")
        self.bad(lambda p: p.update(hashtag_candidates=["#GTA6", "#gta6"]), "duplicates")
        self.bad(lambda p: p.update(hashtag_candidates=[f"#t{i}" for i in range(20)]), "expected")
        self.bad(lambda p: p.update(description_template=" "), "description_template")
        self.bad(lambda p: p["publish_time_hypotheses"].append({"text": "6pm", "kind": "finding"}), "correlations")
        self.bad(lambda p: p.update(source_video_ids=[1]), "strings")

    def test_non_object(self):
        self.assertTrue(playbook.validate([]))
        self.assertTrue(playbook.validate(None))


class TestWriteAndLoad(Base):
    def setUp(self):
        super().setUp()
        self.out = Path(self.tmp.name) / "pb" / "playbook.json"
        self.set_cfg(playbook_path=str(self.out))

    def make(self, day):
        return playbook.build(an(), llm(), NOW + datetime.timedelta(days=day))

    def test_write_then_load(self):
        playbook.write(self.make(0))
        pb, src = playbook.load()
        self.assertEqual((src, playbook.version(pb)), ("file", "2026-11-21T00:00:00Z"))
        self.assertEqual([f for f in self.out.parent.iterdir() if f.suffix == ".tmp" or ".tmp" in f.name], [])

    def test_keeps_previous_two_versions(self):
        for d in range(5):
            playbook.write(self.make(d))
        hist = sorted(f.name for f in (self.out.parent / "history").iterdir())
        self.assertEqual(len(hist), 2)
        self.assertIn("2026-11-24T00-00-00Z", hist[1])              # previous = day 3 (current is day 4)
        self.assertIn("2026-11-23T00-00-00Z", hist[0])
        self.assertEqual(playbook.version(playbook.load()[0]), "2026-11-25T00:00:00Z")

    def test_invalid_playbook_is_refused_and_current_untouched(self):
        playbook.write(self.make(0))
        before = self.out.read_text()
        bad = self.make(1)
        bad["limits"]["tags_max"] = 99
        with self.assertRaises(playbook.PlaybookInvalid):
            playbook.write(bad)
        self.assertEqual(self.out.read_text(), before)
        self.assertEqual(list((self.out.parent / "history").glob("*.json")) if (self.out.parent / "history").exists() else [], [])
        self.assertEqual([f.name for f in self.out.parent.iterdir()], ["playbook.json"])

    def test_missing_file_falls_back_to_builtin(self):
        pb, src = playbook.load()
        self.assertEqual((src, playbook.version(pb)), ("builtin:missing", "builtin"))
        self.assertEqual(playbook.validate(pb), [])

    def test_corrupt_file_falls_back(self):
        self.out.parent.mkdir(parents=True)
        self.out.write_text("{not json", encoding="utf-8")
        pb, src = playbook.load()
        self.assertTrue(src.startswith("builtin:unreadable"))
        self.assertEqual(playbook.version(pb), "builtin")

    def test_schema_invalid_file_falls_back(self):
        self.out.parent.mkdir(parents=True)
        self.out.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        pb, src = playbook.load()
        self.assertTrue(src.startswith("builtin:invalid"))

    def test_load_never_raises_and_returns_copy(self):
        pb, _ = playbook.load()
        pb["metadata_bans"].append("mutated")
        self.assertNotIn("mutated", playbook.load()[0]["metadata_bans"])

    def test_write_failure_leaves_no_temp_file(self):
        with mock.patch("clipforge.research.playbook.os.replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                playbook.write(self.make(0))
        self.assertEqual([f.name for f in self.out.parent.iterdir()], [])


class TestBuildFromDisk(Base):
    def setUp(self):
        super().setUp()
        self.out = Path(self.tmp.name) / "playbook.json"
        self.set_cfg(playbook_path=str(self.out))

    def test_needs_analysis(self):
        self.assertIn("error", playbook.build_from_disk())

    def test_dry_run_writes_nothing(self):
        cache.write_json(research.DIR / "analysis.json", an())
        out = playbook.build_from_disk(dry_run=True)
        self.assertEqual((out["dry_run"], out["problems"]), (True, []))
        self.assertFalse(self.out.exists())

    def test_writes_playbook(self):
        cache.write_json(research.DIR / "analysis.json", an())
        cache.write_json(research.DIR / "llm_analysis.json", llm())
        out = playbook.build_from_disk()
        self.assertEqual(Path(out["written"]), self.out)
        self.assertEqual(playbook.load()[1], "file")
        self.assertEqual(playbook.load()[0]["model_version"], "test-model")

    def test_refuses_to_replace_with_empty_analysis(self):
        empty = patterns.analyze({}, {}, {})
        cache.write_json(research.DIR / "analysis.json", empty)
        self.assertIn("refusing", playbook.build_from_disk()["error"])
        self.assertFalse(self.out.exists())
        self.assertIn("written", playbook.build_from_disk(force=True))

    def test_zero_api_calls(self):
        cache.write_json(research.DIR / "analysis.json", an())
        with mock.patch("clipforge.ai.text_json", side_effect=AssertionError("model called")), \
                mock.patch("clipforge.youtube._yt", side_effect=AssertionError("youtube called")):
            playbook.build_from_disk()


if __name__ == "__main__":
    unittest.main()
