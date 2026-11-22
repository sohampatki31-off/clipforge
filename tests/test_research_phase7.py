"""Phase 7 tests: manual browser-research sheet. The module must never touch the network."""
import json, socket, unittest
from pathlib import Path
from unittest import mock

import clipforge.research as research
from clipforge.research import browser_notes as bn, cache, patterns, report
from test_research_phase1 import Base
from test_research_phase3 import corpus


class TestBrowserNotes(Base):
    def seed(self):
        v, r = corpus()
        for i, x in enumerate(r.values()):
            if x["status"] in ("winner", "loser"):
                x["breakout_score"] = 95 - i if x["status"] == "winner" else 5 + i
        cache.write_json(research.DIR / "videos.json", v)
        cache.write_json(research.DIR / "scores.json", r)

    def notes(self):
        return cache.read_json(research.DIR / "browser_notes.json")

    def test_sample_is_small_mixed_and_capped(self):
        self.seed()
        out = bn.make_sample(6)
        e = self.notes()["entries"]
        self.assertEqual((out["new_entries"], len(e)), (6, 6))
        self.assertEqual(sorted({x["status"] for x in e}), ["loser", "winner"])
        self.assertEqual(sum(x["status"] == "winner" for x in e), 3)
        self.assertEqual(len(bn.pick({str(i): {"id": str(i), "status": "winner", "breakout_score": i} for i in range(50)}, n=500)), 20)

    def test_sheet_has_links_but_no_competitor_titles(self):
        self.seed()
        bn.make_sample(4)
        blob = (research.DIR / "browser_sample.md").read_text() + json.dumps(self.notes())
        self.assertIn("https://www.youtube.com/shorts/", blob)
        self.assertNotIn("He thought the cops were gone", blob)
        self.assertNotIn("insane moment", blob)

    def test_second_sample_skips_videos_already_sampled(self):
        self.seed()
        bn.make_sample(6)
        first = {x["video_id"] for x in self.notes()["entries"]}
        bn.make_sample(6)
        ids = [x["video_id"] for x in self.notes()["entries"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreater(len(ids), len(first))

    def test_no_scores_gives_error(self):
        self.assertIn("error", bn.make_sample(4))

    def test_ingest_aggregates_only_done_and_valid_entries(self):
        self.seed()
        bn.make_sample(6)
        doc = self.notes()
        for e in doc["entries"][:4]:
            e.update(done=True, cover_treatment="face_closeup" if e["status"] == "winner" else "gameplay_frame",
                     series_label=e["status"] == "winner", first_visual="action", transcript_note="Quick payoff. https://x.example/a")
        doc["entries"][4].update(done=True, cover_treatment="banana", series_label=True, first_visual="action")      # invalid
        cache.write_json(research.DIR / "browser_notes.json", doc)
        out = bn.ingest()
        s = cache.read_json(research.DIR / "browser_summary.json")
        self.assertEqual((out["completed"], len(out["problems"])), (4, 1))
        self.assertEqual((s["sampled"], s["completed"], s["kind"]), (6, 4, "hypothesis"))
        self.assertEqual(s["cover_treatment"]["winner"]["counts"], {"face_closeup": 3})      # first 4 entries: 3 winners + 1 loser
        self.assertEqual(s["series_label"]["loser"]["counts"], {"False": 1})

    def test_free_text_is_trimmed_and_links_removed(self):
        e, p = bn.clean_entry({"video_id": "a", "cover_treatment": "other", "first_visual": "other", "series_label": False,
                               "transcript_note": "see https://youtu.be/abc " + "x" * 500})
        self.assertEqual(p, [])
        self.assertNotIn("http", e["transcript_note"])
        self.assertLessEqual(len(e["transcript_note"]), bn.NOTE_LEN)

    def test_ingest_without_completed_entries_writes_nothing(self):
        self.seed()
        bn.make_sample(4)
        out = bn.ingest()
        self.assertFalse(out["written"])
        self.assertFalse((research.DIR / "browser_summary.json").exists())

    def test_ingest_needs_a_sheet(self):
        self.assertIn("error", bn.ingest())

    def test_never_touches_network(self):
        self.seed()
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network")), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                mock.patch("clipforge.youtube._yt", side_effect=AssertionError("youtube")):
            bn.make_sample(4)
            bn.ingest()

    def test_report_includes_manual_sample_section(self):
        self.seed()
        patterns.run()
        bn.make_sample(4)
        doc = self.notes()
        for e in doc["entries"]:
            e.update(done=True, cover_treatment="other", series_label=False, first_visual="action")
        cache.write_json(research.DIR / "browser_notes.json", doc)
        bn.ingest()
        self.set_cfg(report_path=str(Path(self.tmp.name) / "r.md"))
        text = report.write().read_text(encoding="utf-8")
        self.assertIn("## Manual browser sample (hypothesis)", text)


if __name__ == "__main__":
    unittest.main()
