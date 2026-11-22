"""Thin YouTube Data API wrapper: every call goes cache -> quota ledger -> network, and a dry run never touches the network.
Reuses ClipForge's existing OAuth login (youtube._yt); no separate credentials."""
import re
import clipforge.research as research
from . import cache, quota

_DUR = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$")

SEARCH_FIELDS = ("nextPageToken,items(id/videoId,snippet(channelId,channelTitle,title,description,publishedAt,"
                 "liveBroadcastContent))")


def parse_iso_duration(s):
    """'PT1M5S' -> 65.0 seconds; None for anything unparseable (e.g. live placeholders 'P0D')."""
    m = _DUR.match(s or "")
    if not m or not any(m.groups()):
        return None
    d, h, mi, sec = m.groups()
    total = int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(sec or 0)
    return total or None


class Client:
    def __init__(self, dry_run=False, service=None, ledger=None, store=None):
        self.dry_run = dry_run
        self._service = service
        self.ledger = ledger or quota.Ledger()
        self.cache = store or cache.Cache()
        self.planned = []          # dry run: what WOULD have been called
        self.stats = {"network": 0, "cache_hits": 0, "units": 0}

    def _svc(self):
        if self._service is None:
            from .. import youtube
            self._service = youtube._yt()
        return self._service

    def _call(self, endpoint, params, ttl_hours, run):
        """run(service, params) -> response dict. Returns (response | None, from_cache)."""
        c = research.cfg()
        self.last_path = self.cache.path(endpoint, params)      # where the raw response lives (for the video record)
        hit = self.cache.get(endpoint, params, ttl_hours)
        if hit is not None:
            self.stats["cache_hits"] += 1
            if not self.dry_run:
                self.ledger.record(endpoint, cache_hit=True)
            return hit, True
        if self.dry_run:
            self.planned.append({"endpoint": endpoint, "params": params, "units": quota.unit_cost(endpoint, c)})
            return None, False
        self.ledger.check(endpoint, 1, c)
        try:
            resp = self._execute(run, params)
        except Exception as e:
            if "quotaExceeded" in str(e) or "dailyLimitExceeded" in str(e):
                self.ledger.block()
                raise quota.QuotaExceeded("YouTube reported quotaExceeded") from e
            raise
        self.ledger.record(endpoint, 1, c)          # recorded after the call: a failed call is not billed locally
        self.stats["network"] += 1
        self.stats["units"] += quota.unit_cost(endpoint, c)
        self.cache.put(endpoint, params, resp)
        return resp, False

    def _execute(self, run, params, tries=3):
        last = None
        for i in range(tries):
            try:
                return run(self._svc(), params)
            except Exception as e:
                last = e
                status = getattr(getattr(e, "resp", None), "status", None)
                if status is None or int(status) < 500:
                    raise
        raise last

    # ---- endpoints -------------------------------------------------------------------------------------------
    def search(self, q, order="date", published_after=None, published_before=None, page_token=None):
        c = research.cfg()
        p = {"part": "snippet", "type": "video", "q": q, "maxResults": min(int(c["max_results_per_query"]), 50),
             "order": order, "videoDuration": "short", "regionCode": c["region_code"],
             "relevanceLanguage": c["relevance_language"], "safeSearch": "none", "fields": SEARCH_FIELDS}
        for k, v in (("publishedAfter", published_after), ("publishedBefore", published_before), ("pageToken", page_token)):
            if v:
                p[k] = v
        return self._call("search", p, float(c["search_cache_hours"]), lambda s, pr: s.search().list(**pr).execute())

    def videos(self, ids):
        ids = list(ids)[:50]
        p = {"part": "snippet,contentDetails,statistics,status,topicDetails,liveStreamingDetails", "id": ",".join(ids)}
        return self._call("videos", p, float(research.cfg()["stats_cache_hours"]), lambda s, pr: s.videos().list(**pr).execute())

    def videos_own(self, ids):
        """Our own uploads: only the parts needed for snapshots (1 unit per 50 ids) with a short cache, so 1h/6h horizons stay accurate."""
        ids = sorted(set(ids))[:50]
        p = {"part": "snippet,statistics,status", "id": ",".join(ids)}
        ttl = float(research.cfg().get("own_cache_minutes", 10)) / 60
        return self._call("videos_own", p, ttl, lambda s, pr: s.videos().list(**pr).execute())

    def channels(self, ids):
        ids = list(ids)[:50]
        p = {"part": "snippet,statistics,contentDetails,topicDetails,brandingSettings", "id": ",".join(ids)}
        return self._call("channels", p, float(research.cfg()["stats_cache_hours"]), lambda s, pr: s.channels().list(**pr).execute())
