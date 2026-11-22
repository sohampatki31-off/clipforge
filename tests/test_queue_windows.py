"""Daily posting windows: every time lands inside its window, spacing/nudges are stable, no slot too soon or too close."""
import datetime, unittest
from clipforge import scheduler as S

W = {"mon": [["12:00", "14:00", 2], ["19:00", "22:00", 3]], "sun": [["10:00", "12:00", 2]]}
UTC = datetime.timezone.utc


class TestWindows(unittest.TestCase):
    def test_times_inside_windows_and_counts(self):
        mon = datetime.date(2026, 11, 23)
        ts = S.window_times(mon, W)
        self.assertEqual(len(ts), 5)
        mins = [t.hour * 60 + t.minute for t in ts]
        self.assertTrue(all(720 <= m <= 840 for m in mins[:2]) and all(1140 <= m <= 1320 for m in mins[2:]))
        self.assertEqual(ts, S.window_times(mon, W))                      # stable: same day, same times

    def test_day_without_windows_is_empty(self):
        self.assertEqual(S.window_times(datetime.date(2026, 11, 24), W), [])   # a Tuesday

    def test_plan_skips_soon_and_close_slots(self):
        tz = S._tz()
        now = datetime.datetime(2026, 11, 23, 12, 0, tzinfo=tz).astimezone(UTC)
        taken = [datetime.datetime(2026, 11, 23, 13, 40, tzinfo=tz).astimezone(UTC)]
        slots = S.plan_slots_windows(W, 2, now, taken)
        self.assertTrue(all(s >= now + datetime.timedelta(minutes=10) for s in slots))
        self.assertTrue(all(abs((s - t).total_seconds()) > 1800 for s in slots for t in taken))
        self.assertEqual(slots, sorted(slots))


if __name__ == "__main__":
    unittest.main()
