"""Manual posting plan: per-day counts inside the windows, your order, moves of queued / uploaded clips, locked posts."""
import datetime, json, tempfile, unittest
from pathlib import Path
from unittest import mock
from clipforge import planner as P, scheduler as S

UTC = datetime.timezone.utc
W = {d: [["12:00", "14:00", 2], ["19:00", "22:00", 3]] for d in S.DAYS}


def clip(cid, approved=True, status="new", created="2026-11-20T10:00:00"):
    return {"id": cid, "title": "t " + cid, "approved": approved, "status": status, "created": created, "duration": 30,
            "source": {"title": "s"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.queue = []
        self.clips = {}
        tz = S._tz()
        self.now = datetime.datetime(2026, 11, 23, 9, 0, tzinfo=tz).astimezone(UTC)      # a Monday morning
        pats = [mock.patch.object(P, "F", self.tmp / "plan.json"),
                mock.patch.object(P, "_windows", lambda: W),
                mock.patch.object(P, "_extra_windows", lambda: []),
                mock.patch.object(S, "_load", lambda: [dict(i) for i in self.queue]),
                mock.patch.object(S, "_now", lambda: self.now),
                mock.patch.object(P.store, "all_clips", lambda: list(self.clips.values())),
                mock.patch.object(P.store, "load", lambda cid: dict(self.clips[cid])),
                mock.patch.object(P.store, "update", self._update),
                mock.patch.object(S, "_set", self._set),
                mock.patch.object(S, "schedule", self._schedule),
                mock.patch.object(P.youtube, "set_publish_at", mock.Mock())]
        for p in pats:
            p.start()
            self.addCleanup(p.stop)

    def _update(self, cid, **kw):
        self.clips[cid].update(kw)
        return self.clips[cid]

    def _set(self, qid, **kw):
        for i in self.queue:
            if i["id"] == qid:
                i.update(kw)

    def _schedule(self, cid, at, privacy=None):
        it = {"id": "q" + cid, "cid": cid, "at": at, "status": "scheduled"}
        self.queue.append(it)
        return it


class TestCounts(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(P, "_extra_windows", lambda: [])
        p.start()
        self.addCleanup(p.stop)

    def test_split_keeps_proportion_and_total(self):
        wins = [["12:00", "14:00", 2], ["19:00", "22:00", 3]]
        for n in range(0, 11):
            got = [w[2] for w in P.split_count(wins, n)]
            self.assertEqual(sum(got), n)
        self.assertEqual([w[2] for w in P.split_count(wins, 5)], [2, 3])
        self.assertEqual([w[2] for w in P.split_count(wins, 6)], [2, 4])           # the extra post goes to the evening
        self.assertEqual([w[2] for w in P.split_count(wins, 10)], [4, 6])

    def test_day_times_inside_windows(self):
        with mock.patch.object(P, "_windows", lambda: W):
            ts = P.day_times(datetime.date(2026, 11, 29), 8)
        self.assertEqual(len(ts), 8)
        mins = sorted(t.hour * 60 + t.minute for t in ts)
        self.assertTrue(all(720 <= m <= 840 or 1140 <= m <= 1320 for m in mins))


class TestPlan(Base):
    def test_order_and_counts(self):
        for c in ("a", "b", "c", "d", "e", "f", "g"):
            self.clips[c] = clip(c)
        P.set_order(["g", "a"])
        P.set_day("2026-11-23", 6)
        p = P.plan(2, self.now)
        ids = [r["id"] for r in p["rows"]]
        self.assertEqual(ids[:2], ["g", "a"])                                     # your order first
        self.assertEqual(len([r for r in p["rows"] if r["to"].startswith("2026-11-23")]), 6)
        self.assertEqual([r["to"] for r in p["rows"]], sorted(r["to"] for r in p["rows"]))
        self.assertFalse(p["unplaced"])

    def test_posted_and_unapproved_left_out(self):
        self.clips["a"] = clip("a")
        self.clips["b"] = clip("b", status="posted")
        self.clips["c"] = clip("c", approved=False)
        self.assertEqual([c["id"] for c in P.approved(self.now)], ["a"])

    def test_apply_moves_uploaded_on_youtube_and_adds_new(self):
        self.clips["up"] = {**clip("up", status="posted"), "youtube_id": "VID"}      # uploads mark the clip posted
        self.clips["n"] = clip("n")
        later = S._iso(self.now + datetime.timedelta(days=3))
        self.queue.append({"id": "q1", "cid": "up", "at": later, "status": "uploaded"})
        P.set_order(["n", "up"])
        r = P.apply(2)
        self.assertFalse(r["errors"])
        moved = next(i for i in self.queue if i["id"] == "q1")
        self.assertNotEqual(moved["at"], later)
        P.youtube.set_publish_at.assert_called_once_with("VID", moved["at"])
        new = next(i for i in self.queue if i["cid"] == "n")
        self.assertLess(new["at"], moved["at"])                                   # n is first in your order

    def test_locked_post_is_not_moved(self):
        self.clips["soon"] = clip("soon")
        self.clips["x"] = clip("x")
        soon = S._iso(self.now + datetime.timedelta(minutes=5))
        self.queue.append({"id": "q1", "cid": "soon", "at": soon, "status": "uploaded"})
        p = P.plan(1, self.now)
        self.assertEqual([c["id"] for c in p["locked"]], ["soon"])
        self.assertNotIn("soon", [r["id"] for r in p["rows"]])

    def test_hold_all_then_plan_again(self):
        self.clips["up"] = {**clip("up", status="posted"), "youtube_id": "VID"}
        self.clips["q"] = clip("q")
        self.clips["soon"] = {**clip("soon", status="posted"), "youtube_id": "V2"}
        self.queue += [{"id": "q1", "cid": "up", "at": S._iso(self.now + datetime.timedelta(days=1)), "status": "uploaded"},
                       {"id": "q2", "cid": "q", "at": S._iso(self.now + datetime.timedelta(days=1, hours=2)), "status": "scheduled"},
                       {"id": "q3", "cid": "soon", "at": S._iso(self.now + datetime.timedelta(minutes=5)), "status": "uploaded"}]
        r = P.hold_all()
        self.assertEqual((r["held_on_youtube"], r["unqueued"], r["left_about_to_post"]), (1, 1, 1))
        P.youtube.set_publish_at.assert_called_once_with("VID", None)                  # schedule removed, video kept
        st = {i["id"]: i["status"] for i in self.queue}
        self.assertEqual(st, {"q1": "held", "q2": "cancelled", "q3": "uploaded"})
        ids = [c["id"] for c in P.approved(self.now)]
        self.assertIn("up", ids)                                                       # still in the Approved list
        self.assertIn("q", ids)
        P.youtube.set_publish_at.reset_mock()
        P.apply(1)
        q1 = next(i for i in self.queue if i["id"] == "q1")
        self.assertEqual(q1["status"], "uploaded")                                     # scheduled again on YouTube
        P.youtube.set_publish_at.assert_called_once_with("VID", q1["at"])

    def test_cross_drops_clip_and_unschedules_on_youtube(self):
        self.clips["up"] = {**clip("up", status="posted"), "youtube_id": "VID"}
        self.clips["q"] = clip("q")
        self.queue += [{"id": "q1", "cid": "up", "at": S._iso(self.now + datetime.timedelta(days=1)), "status": "uploaded"},
                       {"id": "q2", "cid": "q", "at": S._iso(self.now + datetime.timedelta(days=2)), "status": "scheduled"}]
        P.set_order(["up", "q"])
        P.unapprove("up")
        P.unapprove("q")
        P.youtube.set_publish_at.assert_called_once_with("VID", None)
        self.assertEqual({i["id"]: i["status"] for i in self.queue}, {"q1": "held", "q2": "cancelled"})
        self.assertEqual(P.approved(self.now), [])                                     # gone from the list
        self.assertEqual(P._load()["order"], [])
        self.clips["up"]["approved"] = True                                            # approving again brings it back
        self.assertEqual([c["id"] for c in P.approved(self.now)], ["up"])

    def test_day_count_limits(self):
        with self.assertRaises(ValueError):
            P.set_day("2026-11-23", 11)


class TestExtraSlot(unittest.TestCase):
    OPTS = [["15:00", "17:00"], ["22:20", "23:45"], ["00:15", "01:15"], ["03:00", "04:30"]]

    def setUp(self):
        for p in (mock.patch.object(P, "_windows", lambda: W), mock.patch.object(P, "_extra_windows", lambda: self.OPTS)):
            p.start()
            self.addCleanup(p.stop)

    def test_five_a_day_is_four_in_windows_and_one_extra(self):
        for k in range(14):
            day = datetime.date(2026, 11, 22) + datetime.timedelta(days=k)
            ts = P.day_times(day, 5)
            self.assertEqual(len(ts), 5)
            mins = [t.hour * 60 + t.minute for t in ts]
            inside = [m for m in mins if 720 <= m <= 840 or 1140 <= m <= 1320]
            self.assertEqual(len(inside), 4, (day, mins))                      # 2 midday + 2 evening
            odd = [m for m in mins if m not in inside]
            self.assertEqual(len(odd), 1)
            self.assertTrue(any(a * 60 + 0 <= odd[0] <= b * 60 + 59 for a, b in ((15, 16), (22, 23), (0, 1), (3, 4))), odd)
            self.assertEqual(ts, P.day_times(day, 5))                           # stable for a given date

    def test_extra_is_not_always_the_same_part_of_the_day(self):
        kinds = {P.extra_time(datetime.date(2026, 11, 22) + datetime.timedelta(days=k)).hour for k in range(30)}
        self.assertGreaterEqual(len({h // 6 for h in kinds}), 3)

    def test_past_extra_slot_is_replaced_by_a_future_one(self):
        tz = S._tz()
        day = datetime.date(2026, 11, 22)
        now = datetime.datetime(2026, 11, 22, 14, 0, tzinfo=tz).astimezone(UTC)
        t = P.extra_time(day, now)
        self.assertGreater(t.astimezone(UTC), now)

    def test_single_post_day_has_no_extra(self):
        self.assertEqual(len(P.day_times(datetime.date(2026, 11, 23), 1)), 1)


class TestInstagramOrder(unittest.TestCase):
    def test_posts_oldest_first_and_waits_between_reels(self):
        tz_now = datetime.datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
        q = [{"id": "b", "cid": "cb", "at": S._iso(tz_now - datetime.timedelta(hours=1)), "status": "uploaded"},
             {"id": "a", "cid": "ca", "at": S._iso(tz_now - datetime.timedelta(hours=3)), "status": "uploaded"},
             {"id": "c", "cid": "cc", "at": S._iso(tz_now - datetime.timedelta(hours=2)), "status": "uploaded"}]
        posted = []

        def setit(qid, **kw):
            for i in q:
                if i["id"] == qid:
                    i.update(kw)
        clock = [tz_now]
        with mock.patch.object(S.instagram, "configured", lambda: True),                 mock.patch.object(S.config, "load", lambda: {"instagram": {"auto_post": True}}),                 mock.patch.object(S, "_load", lambda: [dict(i) for i in q]), mock.patch.object(S, "_set", setit),                 mock.patch.object(S, "_now", lambda: clock[0]),                 mock.patch.object(S.store, "load", lambda cid: {}),                 mock.patch.object(S.instagram, "publish", lambda cid: posted.append(cid)):
            self.assertTrue(S._ig_tick())
            self.assertEqual(posted, ["ca"])                                  # the oldest slot first
            self.assertFalse(S._ig_tick())                                    # too soon after the last one: waits
            clock[0] += datetime.timedelta(minutes=S.IG_MIN_GAP_MIN + 1)
            self.assertTrue(S._ig_tick())
            self.assertEqual(posted, ["ca", "cc"])


if __name__ == "__main__":
    unittest.main()
