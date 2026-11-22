"""Local quota ledger. YouTube resets quota at midnight Pacific Time, so days are counted in Pacific Time.
It only sees OUR research calls (uploads and analytics.py share the project quota), so the caps are deliberately low."""
import datetime
import clipforge.research as research
from . import cache

UTC = datetime.timezone.utc


class QuotaExceeded(Exception):
    pass


def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def pacific_now(now=None):
    now = (now or datetime.datetime.now(UTC)).astimezone(UTC)
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo("America/Los_Angeles"))
    except Exception:   # Windows without tzdata: US rules (2nd Sunday March 02:00 -> 1st Sunday Nov 02:00 local)
        y = now.year
        s = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(10), UTC)
        e = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(9), UTC)
        off = -7 if s <= now < e else -8
        return now.astimezone(datetime.timezone(datetime.timedelta(hours=off)))


def pacific_day(now=None):
    return pacific_now(now).date().isoformat()


def unit_cost(endpoint, c=None):
    c = c or research.cfg()
    return int(c["search_unit_cost"]) if endpoint == "search" else 1


class Ledger:
    def __init__(self, path=None, clock=None):
        self.path = path or (research.DIR / "quota_ledger.json")
        self.clock = clock or (lambda: datetime.datetime.now(UTC))

    def _day(self, d):
        return d.setdefault("days", {}).setdefault(pacific_day(self.clock()), {
            "searches": 0, "units": 0, "by_endpoint": {}, "cache_hits": 0, "blocked": False})

    def today(self):
        return dict(self._day(cache.read_json(self.path, {})))

    def limits(self, c=None):
        c = c or research.cfg()
        return {"searches": min(int(c["daily_search_cap"]), int(c["absolute_search_ceiling"]), 100),
                "units": int(c["daily_units_cap"])}

    def check(self, endpoint, calls=1, c=None):
        """Raises QuotaExceeded if `calls` more calls of this endpoint would pass a cap."""
        c = c or research.cfg()
        t, lim = self.today(), self.limits(c)
        if t["blocked"]:
            raise QuotaExceeded("YouTube reported quotaExceeded today; research paused until midnight Pacific Time")
        if endpoint == "search" and t["searches"] + calls > lim["searches"]:
            raise QuotaExceeded(f"search cap reached ({t['searches']}/{lim['searches']} today)")
        if t["units"] + calls * unit_cost(endpoint, c) > lim["units"]:
            raise QuotaExceeded(f"research units cap reached ({t['units']}/{lim['units']} today)")

    def record(self, endpoint, calls=1, c=None, cache_hit=False):
        with cache.locked(self.path):
            d = cache.read_json(self.path, {})
            day = self._day(d)
            if cache_hit:
                day["cache_hits"] += 1
            else:
                day["units"] += calls * unit_cost(endpoint, c)
                if endpoint == "search":
                    day["searches"] += calls
                day["by_endpoint"][endpoint] = day["by_endpoint"].get(endpoint, 0) + calls
            for k in sorted(d["days"])[:-30]:
                d["days"].pop(k)
            cache.write_json(self.path, d)

    def block(self):
        with cache.locked(self.path):
            d = cache.read_json(self.path, {})
            self._day(d)["blocked"] = True
            cache.write_json(self.path, d)

    def remaining(self, c=None):
        t, lim = self.today(), self.limits(c)
        return {"searches": lim["searches"] - t["searches"], "units": lim["units"] - t["units"]}
