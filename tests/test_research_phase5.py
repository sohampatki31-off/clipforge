"""Phase 5 tests: guardrails, per-clip writer, wiring into seo/generate/scheduler. No network, no real store."""
import random, unittest
from unittest import mock

import clipforge.research as research
from clipforge import generate, scheduler, seo
from clipforge.research import metadata_guard as g, playbook, writer
from test_research_phase1 import Base

CTX = {"transcript": "oh no he drives straight into the river and the cops completely lose him",
       "duration": 30, "source": {"title": "Streamer plays GTA VI first time", "channel": "SomeStreamer", "url": "https://youtu.be/abc"}}
CFG = {"seo": {"provider": "auto", "credit_source": True, "base_tags": ["GTA 6"]}, "ai": {"gemini_text_model": "m"},
       "thumbnail": {"enabled": False}, "clip": {"mode": "shorts"}}


def good(**over):
    r = {"title_candidates": ["Escaped the cops by driving into the river", "River escape fools the police", "Cops lose him in the water"],
         "selected_title": "Escaped the cops by driving into the river", "title_formula": "event then twist",
         "description": "He floors it into the river and the police completely lose track of him. A chaotic getaway from the full session.",
         "hashtags": ["#GTA6", "#PoliceChase", "#GTA6Gameplay", "#GamingShorts"],
         "tags": ["gta 6", "gta 6 police chase", "river escape", "gaming shorts", "gta vi gameplay", "shirley", "okay"],
         "hook_type": "surprise", "thumb_text": "RIVER ESCAPE", "metadata_confidence": "high",
         "judge": {"relevant": True, "viral_score": 8, "safe": True, "reason": "clear chase payoff"}}
    r.update(over)
    return r


class TestTitleGuard(unittest.TestCase):
    def t(self, title, **kw):
        return g.check_title(title, kw.pop("ctx", CTX), **kw)

    def test_good_title_passes(self):
        self.assertEqual(self.t("Escaped the cops by driving into the river"), [])

    def test_generic_titles_rejected(self):
        for bad in ("GTA 6: Insane Moment", "GTA 6 Crazy Clip", "Insane gameplay", "GTA 6"):
            self.assertTrue(any("generic" in p for p in self.t(bad)), bad)

    def test_caps_and_punctuation(self):
        self.assertTrue(any("CAPS" in p for p in self.t("THE COPS LOSE HIM IN THE RIVER")))
        self.assertTrue(any("CAPS" in p for p in self.t("Cops LOSE him in the RIVER again")))
        self.assertTrue(any("punctuation" in p for p in self.t("The cops lose him in the river!!")))
        self.assertTrue(any("punctuation" in p for p in self.t("Wait what happened here??")))
        self.assertEqual(self.t("GTA 6 getaway... then the river"), [])

    def test_unsupported_claims(self):
        self.assertTrue(any("unsupported claim" in p for p in self.t("GTA 6 leaked river escape")))
        self.assertTrue(any("confirmed" in p for p in self.t("Rockstar confirmed this river escape")))
        ctx = {**CTX, "transcript": "this is the leaked trailer"}
        self.assertEqual(self.t("The leaked trailer river scene", ctx=ctx), [])      # said in the clip itself

    def test_length(self):
        self.assertTrue(any("70" in p for p in self.t("The cops completely lose him after he drives into the river at night again and again")))
        self.assertTrue(any("100" in p for p in self.t("cops " * 30)))

    def test_exact_and_near_duplicates(self):
        recent = ["Escaped the cops by driving into the river"]
        self.assertTrue(any("duplicate" in p for p in self.t("Escaped the cops by driving into the river", recent_titles=recent)))
        self.assertTrue(any("duplicate" in p for p in self.t("escaped the cops, by driving into the river!", recent_titles=recent)))
        self.assertTrue(any("duplicate" in p for p in self.t("Escaped the cops by driving into a river", recent_titles=recent)))
        self.assertEqual(self.t("Helicopter crash ends the heist early", recent_titles=recent), [])

    def test_threshold_is_configurable(self):
        recent = ["Cops lose him in the river"]
        self.assertEqual(self.t("Cops lose him in the water", recent_titles=recent, limits={"similarity_threshold": 0.99}), [])
        self.assertTrue(self.t("Cops lose him in the water", recent_titles=recent, limits={"similarity_threshold": 0.5}))

    def test_only_last_100_titles_count(self):
        old = ["Escaped the cops by driving into the river"] + [f"filler title number {i} about nothing" for i in range(100)]
        self.assertEqual(self.t("Escaped the cops by driving into the river", recent_titles=old), [])

    def test_formula_streak(self):
        self.assertTrue(any("in a row" in p for p in self.t("Cops lose him in the water", recent_formulas=["x", "x", "x"], formula="x")))
        self.assertEqual(self.t("Cops lose him in the water", recent_formulas=["x", "y", "x"], formula="x"), [])
        self.assertEqual(self.t("Cops lose him in the water", recent_formulas=["plain_label"] * 3, formula="plain_label"), [])

    def test_transcript_fragment_rejected(self):
        self.assertTrue(any("transcript" in p for p in self.t("GTA 6: He Drives Straight Into The River")))

    def test_profanity(self):
        self.assertTrue(any("profanity" in p for p in self.t("What the fuck happened at the river")))

    def test_similarity_bounds(self):
        self.assertEqual(g.similarity("a b c", "a b c"), 1.0)
        self.assertEqual(g.similarity("", "x"), 0.0)
        self.assertLess(g.similarity("river escape", "helicopter crash"), 0.5)


class TestDescriptionGuard(unittest.TestCase):
    def test_good(self):
        self.assertEqual(g.check_description("He floors it into the river. The police lose him.", CTX), [])

    def test_transcript_dump_rejected(self):
        dump = "oh no he drives straight into the river and the cops completely lose him"
        self.assertTrue(any("transcript" in p for p in g.check_description(dump, CTX)))

    def test_length_hashtags_cta_claims(self):
        self.assertTrue(any("2 sentences" in p for p in g.check_description("One. Two. Three.", CTX)))
        self.assertTrue(any("hashtags" in p for p in g.check_description("Nice escape #GTA6", CTX)))
        self.assertTrue(any("call to action" in p for p in g.check_description("Subscribe and follow for more.", CTX)))
        self.assertTrue(any("claim" in p for p in g.check_description("This leaked footage is wild.", CTX)))
        self.assertTrue(g.check_description("", CTX))


class TestHashtagsAndTags(unittest.TestCase):
    def test_fix_hashtags(self):
        h = g.fix_hashtags(["GTA6", "#fyp", "#viral", "#PoliceChase", "#policechase", "#a b c", "#Shorts", "#One", "#Two", "#Three"],
                           "Cops lose him", CTX)
        self.assertEqual(h, ["#GTA6", "#PoliceChase", "#abc", "#Shorts", "#One"])      # #Shorts is allowed, #fyp/#viral are not
        self.assertNotIn("#fyp", [x.lower() for x in h])
        self.assertEqual(len([x for x in h if x.lower() == "#policechase"]), 1)
        self.assertLessEqual(len(h), 5)

    def test_gta6_dropped_when_inaccurate(self):
        ctx = {"transcript": "cooking pasta", "source": {"title": "Kitchen vlog", "channel": "Chef"}}
        h = g.fix_hashtags(["#GTA6", "#Pasta", "#Cooking", "#Dinner"], "Cooking pasta", ctx)
        self.assertNotIn("#GTA6", h)
        self.assertTrue(g.check_hashtags(["#GTA6", "#Pasta", "#Cooking"], "Cooking pasta", ctx))

    def test_filler_tops_up_to_minimum_only(self):
        h = g.fix_hashtags(["#GTA6"], "Cops lose him", CTX, fillers=["#GamingShorts", "#GTAVI", "#Extra", "#More"])
        self.assertEqual(len(h), 3)

    def test_check_hashtags(self):
        self.assertEqual(g.check_hashtags(["#GTA6", "#PoliceChase", "#GamingShorts"], "Cops lose him", CTX), [])
        self.assertTrue(g.check_hashtags(["#GTA6", "#PoliceChase"], "t", CTX))
        self.assertTrue(g.check_hashtags(["#A1", "#B1", "#C1", "#D1", "#E1", "#F1"], "t", CTX))
        self.assertTrue(g.check_hashtags(["#GTA6", "#gta6", "#Other"], "t", CTX))
        self.assertTrue(g.check_hashtags(["#GTA6", "#fyp", "#Other"], "t", CTX))

    def test_fix_tags_drops_spoken_words_and_profanity(self):
        tags = g.fix_tags(["gta 6", "shirley", "okay", "fucking", "police chase", "gta 6", "river escape", "x" * 40,
                           "subscribe now", "gaming shorts", "gta vi gameplay", "gta 6 clips"], "Cops lose him in the river", CTX)
        for bad in ("shirley", "okay", "fucking", "subscribe now"):
            self.assertNotIn(bad, tags)
        self.assertEqual(len(tags), len(set(tags)))
        self.assertTrue(5 <= len(tags) <= 10)

    def test_fix_tags_tops_up_from_candidates_and_caps_at_ten(self):
        self.assertGreaterEqual(len(g.fix_tags(["gta 6"], "t", CTX, candidates=["gta vi", "gta 6 gameplay", "gta 6 clips", "gaming shorts"])), 5)
        many = [f"gta 6 thing {i}" for i in range(20)]
        self.assertEqual(len(g.fix_tags(many, "t", CTX)), 10)

    def test_check_tags(self):
        ok = ["gta 6", "gta vi", "gta 6 gameplay", "police chase", "gaming shorts"]
        self.assertEqual(g.check_tags(ok, "Cops lose him", CTX), [])
        self.assertTrue(g.check_tags(ok[:3], "t", CTX))
        self.assertTrue(g.check_tags(ok + ["shirley"], "t", CTX))
        self.assertTrue(g.check_tags(ok + ["gta 6"], "t", CTX))
        self.assertTrue(g.check_tags(ok + ["the damn thing " * 3], "t", CTX) is not None)


class TestAssemble(unittest.TestCase):
    pb = playbook.DEFAULT_PLAYBOOK
    limits = playbook.LIMITS

    def run_(self, raw, titles=(), formulas=()):
        return writer.assemble(raw, CTX, self.pb, self.limits, list(titles), list(formulas), CFG)

    def test_happy_path(self):
        m, probs = self.run_(good())
        self.assertEqual(probs, [])
        self.assertEqual(m["title"], "Escaped the cops by driving into the river")
        self.assertEqual(m["title_formula"], "plain_label")
        self.assertEqual(len(m["hashtags"]), 4)
        self.assertTrue(5 <= len(m["tags"]) <= 10)
        self.assertNotIn("shirley", m["tags"])
        self.assertEqual(m["thumb_text"], "RIVER ESCAPE")
        self.assertEqual(m["hook_type"], "surprise")
        self.assertTrue(m["judge"]["relevant"] and m["judge"]["viral_score"] == 8)
        self.assertTrue(all(m["policy_checks"][k] for k in ("title", "description", "hashtags", "tags")))

    def test_description_layout(self):
        m, _ = self.run_(good())
        parts = m["description"].split("\n\n")
        self.assertEqual(len(parts), 3)
        self.assertTrue(parts[1].startswith("Source: Streamer plays GTA VI first time - SomeStreamer\nhttps://youtu.be/abc"))
        self.assertEqual(parts[2], "#GTA6 #PoliceChase #GTA6Gameplay #GamingShorts")
        self.assertNotIn("#", parts[0])

    def test_falls_through_to_first_passing_candidate(self):
        m, _ = self.run_(good(selected_title="GTA 6: Insane Moment"))
        self.assertEqual(m["title"], "Escaped the cops by driving into the river")

    def test_duplicate_of_recent_skips_to_next_candidate(self):
        m, _ = self.run_(good(), titles=["Escaped the cops by driving into the river"])
        self.assertEqual(m["title"], "River escape fools the police")

    def test_all_candidates_bad(self):
        m, probs = self.run_(good(selected_title="GTA 6: Insane Moment", title_candidates=["Crazy clip", "LEAKED GTA 6 footage!!"]))
        self.assertIsNone(m)
        self.assertTrue(probs)

    def test_transcript_dump_description_rejected(self):
        m, probs = self.run_(good(description="oh no he drives straight into the river and the cops completely lose him"))
        self.assertIsNone(m)
        self.assertTrue(any(p.startswith("description") for p in probs))

    def test_bad_shapes(self):
        self.assertIsNone(self.run_("nope")[0])
        self.assertIsNone(self.run_({"selected_title": ""})[0])

    def test_claims_in_thumb_text_stripped_and_invalid_enums_ignored(self):
        m, _ = self.run_(good(thumb_text="LEAKED river fuck escape now", hook_type="clickbait", metadata_confidence="certain"))
        self.assertEqual(m["thumb_text"], "river escape now")
        self.assertIsNone(m["hook_type"])
        self.assertEqual(m["metadata_confidence"], "medium")

    def test_verdict_clamped(self):
        m, _ = self.run_(good(judge={"relevant": False, "viral_score": 99, "safe": "x"}))
        self.assertEqual((m["judge"]["relevant"], m["judge"]["viral_score"]), (False, 10))

    def test_cta_added_once(self):
        m, _ = writer.assemble(good(), CTX, self.pb, self.limits, [], [], CFG, pick_cta="Full session on the source channel.")
        self.assertEqual(m["description"].count("Full session"), 1)


class TestWrite(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(playbook, "path", lambda c=None: research.DIR / "none.json")
        p.start()
        self.addCleanup(p.stop)

    def call(self, replies, **kw):
        with mock.patch("clipforge.ai.text_json", side_effect=replies) as m:
            try:
                return writer.write(CTX, CFG, recents=kw.pop("recents", ([], [])), **kw), m
            except Exception as e:
                return e, m

    def test_success_records_provenance(self):
        meta, m = self.call([good()], rng=random.Random(1))
        self.assertEqual(m.call_count, 1)
        self.assertEqual(m.call_args.kwargs["tag"], "seo")
        self.assertEqual(meta["playbook_version"], "builtin")
        self.assertEqual(meta["playbook_source"], "builtin:missing")
        self.assertEqual(meta["metadata_source"], "ai:m")
        self.assertEqual(meta["metadata_attempts"], 1)
        self.assertIn("metadata_at", meta)

    def test_playbook_version_recorded_from_file(self):
        pb = playbook.build.__globals__["json"].loads(playbook.json.dumps(playbook.DEFAULT_PLAYBOOK))
        pb["playbook_version"] = "2026-11-21T00:00:00Z"
        with mock.patch.object(playbook, "load", lambda c=None: (pb, "file")):
            meta, _ = self.call([good()])
        self.assertEqual((meta["playbook_version"], meta["playbook_source"]), ("2026-11-21T00:00:00Z", "file"))

    def test_second_attempt_gets_the_problems(self):
        bad = good(selected_title="GTA 6: Insane Moment", title_candidates=["Crazy clip"])
        meta, m = self.call([bad, good()])
        self.assertEqual(m.call_count, 2)
        self.assertIn("rejected for these reasons", m.call_args_list[1].args[1])
        self.assertEqual(meta["metadata_attempts"], 2)

    def test_rejected_after_max_attempts(self):
        bad = good(selected_title="GTA 6: Insane Moment", title_candidates=["Crazy clip"])
        err, m = self.call([bad, bad])
        self.assertIsInstance(err, writer.MetadataRejected)
        self.assertEqual(m.call_count, 2)
        self.assertTrue(err.problems)

    def test_attempts_configurable(self):
        self.set_cfg(metadata_max_attempts=1)
        bad = good(selected_title="Crazy clip", title_candidates=[])
        err, m = self.call([bad, good()])
        self.assertIsInstance(err, writer.MetadataRejected)
        self.assertEqual(m.call_count, 1)

    def test_model_failure_is_unavailable_not_fallback_title(self):
        err, m = self.call([RuntimeError("429 RESOURCE_EXHAUSTED")])
        self.assertIsInstance(err, writer.MetadataUnavailable)
        self.assertIn("429", str(err))

    def test_exploration_flag(self):
        class Always:
            def random(self):
                return 0.0
        meta, m = self.call([good()], rng=Always())
        self.assertTrue(meta["exploration"])
        self.assertIn("EXPLORATION RUN", m.call_args.args[1])
        meta, m = self.call([good()], rng=type("N", (), {"random": lambda s: 0.99})())
        self.assertFalse(meta["exploration"])

    def test_prompt_contains_recent_titles_and_playbook(self):
        _, m = self.call([good()], recents=(["Some earlier upload about a heist"], ["plain_label"]))
        prompt = m.call_args.args[1]
        self.assertIn("Some earlier upload about a heist", prompt)
        self.assertIn("Playbook builtin", prompt)
        self.assertIn("Write only metadata supported by the actual clip", prompt)

    def test_recent_uses_only_settled_clips_sorted(self):
        clips = [{"id": "a", "title": "Old", "generated": True, "created": "2026-01-01", "title_formula": "f1"},
                 {"id": "b", "title": "Unsettled", "created": "2026-01-02"},
                 {"id": "c", "title": "Posted", "status": "posted", "created": "2026-01-03", "uploaded_at": "2026-01-04"},
                 {"id": "me", "title": "Self", "generated": True, "created": "2026-01-05"}]
        with mock.patch("clipforge.store.all_clips", return_value=clips):
            titles, formulas = writer.recent("me", 100)
        self.assertEqual((titles, formulas), (["Old", "Posted"], ["f1"]))


class TestWiring(Base):
    def setUp(self):
        super().setUp()
        for k, v in (("ANTHROPIC_API_KEY", ""), ("FREELLM_API_KEY", "x")):
            p = mock.patch.dict("os.environ", {k: v})
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("clipforge.ai.key", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def test_seo_uses_writer_when_on(self):
        with mock.patch("clipforge.research.writer.write", return_value={"title": "T", "description": "D", "tags": [], "thumb_text": "x"}) as w:
            self.assertEqual(seo.generate({**CTX, "cid": "c1"}, CFG)["title"], "T")
        self.assertEqual(w.call_args.kwargs["cid"], "c1")

    def test_unavailable_blocks_by_default_with_retryable_message(self):
        with mock.patch("clipforge.research.writer.write", side_effect=writer.MetadataUnavailable("429")):
            with self.assertRaises(RuntimeError) as cm:
                seo.generate(CTX, CFG)
        self.assertIn("metadata unavailable", str(cm.exception))

    def test_rejected_blocks_by_default(self):
        with mock.patch("clipforge.research.writer.write", side_effect=writer.MetadataRejected(["x"])):
            with self.assertRaises(RuntimeError) as cm:
                seo.generate(CTX, CFG)
        self.assertIn("rejected by guardrails", str(cm.exception))

    def test_block_off_falls_back_to_legacy_path(self):
        self.set_cfg(block_on_failure=False)
        with mock.patch("clipforge.research.writer.write", side_effect=writer.MetadataUnavailable("429")), \
                mock.patch("clipforge.seo._claude", side_effect=RuntimeError("also down")):
            out = seo.generate(CTX, {**CFG, "seo": {**CFG["seo"], "base_hashtags": ["#GTA6"]}})
        self.assertIn("title", out)

    def test_template_mode_never_calls_writer(self):
        cfg = {**CFG, "seo": {**CFG["seo"], "provider": "template", "base_hashtags": ["#GTA6"]}}
        with mock.patch("clipforge.research.writer.write", side_effect=AssertionError("called")):
            self.assertIn("title", seo.generate(CTX, cfg))

    def test_writer_can_be_disabled(self):
        self.set_cfg(metadata_writer=False)
        self.assertFalse(seo._writer_on(CFG))

    def test_generate_title_is_a_free_placeholder_when_writer_on(self):
        cfg = {**CFG, "seo": {**CFG["seo"], "base_hashtags": ["#GTA6"]}}
        with mock.patch("clipforge.ai.text_json", side_effect=AssertionError("AI call at creation")):
            self.assertTrue(seo.generate_title({"transcript": "he drives into the river"}, cfg).startswith("GTA 6"))


class TestGenerateAll(Base):
    def run_generate(self, meta, full, recents=([], [])):
        saved = {}

        def upd(cid, **kw):
            saved.update(kw)
            return {**meta, **saved}
        with mock.patch("clipforge.store.load", return_value=meta), mock.patch("clipforge.store.update", side_effect=upd), \
                mock.patch("clipforge.config.load", return_value=CFG), mock.patch("clipforge.seo.generate", return_value=full), \
                mock.patch("clipforge.research.writer.recent", return_value=recents), \
                mock.patch("clipforge.ai.judge", side_effect=AssertionError("separate judge call")) as j:
            generate.generate_all("c1")
        return saved

    def meta(self, title):
        return {"id": "c1", "title": title, "transcript": CTX["transcript"], "duration": 30, "source": CTX["source"]}

    def full(self):
        return {"title": "Escaped the cops by driving into the river", "description": "D", "tags": ["gta 6"], "thumb_text": "x",
                "title_formula": "plain_label", "playbook_version": "builtin", "hashtags": ["#GTA6"], "judge": {"relevant": True},
                "policy_checks": {"title": True}}

    def test_placeholder_title_is_replaced_and_judge_is_not_a_second_call(self):
        placeholder = seo._template(CFG | {"seo": {**CFG["seo"], "base_hashtags": ["#GTA6"], "base_tags": []}}, {"transcript": CTX["transcript"]})[0]
        with mock.patch("clipforge.seo._template", return_value=(placeholder, "", [], "")):
            s = self.run_generate(self.meta(placeholder), self.full())
        self.assertEqual(s["title"], "Escaped the cops by driving into the river")
        self.assertEqual(s["ai"], {"relevant": True})
        self.assertEqual((s["playbook_version"], s["hashtags"]), ("builtin", ["#GTA6"]))

    def test_generic_existing_title_is_replaced(self):
        with mock.patch("clipforge.seo._template", return_value=("something else", "", [], "")):
            s = self.run_generate(self.meta("GTA 6: Insane Moment"), self.full())
        self.assertEqual(s["title"], "Escaped the cops by driving into the river")

    def test_good_existing_title_is_kept_and_formula_recomputed(self):
        with mock.patch("clipforge.seo._template", return_value=("something else", "", [], "")):
            s = self.run_generate(self.meta("Streamer reaction when the helicopter lands"), self.full())
        self.assertNotIn("title", s)
        self.assertEqual(s["title_formula"], "reaction_when")

    def test_owner_edited_title_is_never_replaced(self):
        m = self.meta("GTA 6: Insane Moment")
        m["title_edited"] = True
        s = self.run_generate(m, self.full())
        self.assertNotIn("title", s)


class TestSchedulerHold(unittest.TestCase):
    def test_metadata_unavailable_holds_without_using_an_attempt(self):
        it = {"id": "q1", "cid": "c1", "at": "2026-11-21T10:00:00Z", "attempts": 0}
        sets = []
        with mock.patch.object(scheduler.store, "load", return_value={"status": "new"}), \
                mock.patch.object(scheduler.poster, "post", side_effect=RuntimeError("metadata unavailable (text model busy)")), \
                mock.patch.object(scheduler, "_set", side_effect=lambda q, **kw: sets.append(kw)):
            scheduler._run_one(it)
        self.assertEqual(sets[-1]["status"], "scheduled")
        self.assertNotIn("attempts", sets[-1])
        self.assertIn("metadata unavailable", sets[-1]["error"])
        self.assertIn("next_attempt_at", sets[-1])


if __name__ == "__main__":
    unittest.main()
