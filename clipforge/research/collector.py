"""Discovery: run a query pack (one search page per query), dedupe by video ID, remember which queries found each video.
Records land in data/research/videos.json; details (duration, stats, tags) are added later by enrichment (Phase 2)."""
import datetime
import clipforge.research as research
from . import cache, query_packs, quota

UTC = datetime.timezone.utc


def _now_iso(now=None):
    return (now or datetime.datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


def merge_search(videos, resp, spec, raw_path, now=None):
    """Merge one search response into the {id: record} dict. Returns (new, seen_again)."""
    new = again = 0
    t = _now_iso(now)
    for it in (resp or {}).get("items", []):
        vid = (it.get("id") or {}).get("videoId")
        sn = it.get("snippet") or {}
        if not vid:
            continue
        src = {"q": spec["q"], "order": spec["order"], "pack": spec["pack"], "at": t}
        rec = videos.get(vid)
        if rec is None:
            videos[vid] = {"id": vid, "channel_id": sn.get("channelId"), "channel_title": sn.get("channelTitle"),
                           "title": sn.get("title"), "description": sn.get("description"),
                           "published_at": sn.get("publishedAt"), "live_status": sn.get("liveBroadcastContent"),
                           "first_seen": t, "last_seen": t, "queries": [src], "raw_path": raw_path, "details": False}
            new += 1
        else:
            rec["last_seen"] = t
            if not any(q["q"] == src["q"] and q["order"] == src["order"] for q in rec["queries"]):
                rec["queries"].append(src)
            again += 1
    return new, again


def discover(client, pack="weekly", max_search_calls=None, now=None):
    """Returns a summary dict. Stops cleanly (no exception) when a quota cap is hit."""
    c = research.cfg()
    cap = int(max_search_calls or c["max_search_calls_per_run"])
    specs = query_packs.plan(pack, now=now, max_calls=cap, recent_days=int(c["recent_days"]),
                             daily_recent_days=int(c["daily_recent_days"]), daily_queries=int(c["daily_queries"]))
    path = research.DIR / "videos.json"
    summary = {"pack": pack, "planned_searches": len(specs), "searches_run": 0, "cache_hits": 0, "new_videos": 0,
               "seen_again": 0, "stopped": None, "dry_run": client.dry_run}
    with cache.locked(path):
        videos = cache.read_json(path, {})
        for spec in specs:
            try:
                resp, hit = client.search(spec["q"], spec["order"], spec.get("published_after"), spec.get("published_before"))
            except quota.QuotaExceeded as e:
                summary["stopped"] = str(e)
                break
            except Exception as e:
                summary["stopped"] = f"error on '{spec['q']}': {str(e)[:150]}"
                break
            if resp is None:                       # dry run, nothing cached
                continue
            summary["cache_hits" if hit else "searches_run"] += 1
            n, a = merge_search(videos, resp, spec, f"cache/{client.last_path.name}", now)
            summary["new_videos"] += n
            summary["seen_again"] += a
        if not client.dry_run:
            cache.write_json(path, videos)
        summary["total_videos"] = len(videos)
    if client.dry_run:
        summary["would_call"] = len(client.planned)
        summary["would_cost_units"] = sum(p["units"] for p in client.planned)
    return summary



# ---- enrichment (Phase 2): videos.list / channels.list ----------------------------------------------------------------
import math


def _int(d, k):
    try:
        return int(d[k])
    except (KeyError, TypeError, ValueError):
        return None          # hidden (likes/subscribers) or disabled (comments) - never treated as zero


def parse_video(item, observed, c=None):
    from .youtube_client import parse_iso_duration
    c = c or research.cfg()
    sn, cd, st = item.get("snippet") or {}, item.get("contentDetails") or {}, item.get("status") or {}
    stats, td, ls = item.get("statistics") or {}, item.get("topicDetails") or {}, item.get("liveStreamingDetails")
    dur = parse_iso_duration(cd.get("duration"))
    loc = sn.get("localized") or {}
    return {"duration_s": dur,
            "short_like": dur is not None and c["min_short_seconds"] <= dur <= c["max_short_seconds"],
            "category_id": sn.get("categoryId"), "language": sn.get("defaultLanguage") or sn.get("defaultAudioLanguage"),
            "title": sn.get("title"), "description": sn.get("description"), "published_at": sn.get("publishedAt"),
            "channel_id": sn.get("channelId"), "channel_title": sn.get("channelTitle"),
            "localized_title": loc.get("title"), "localized_description": loc.get("description"),
            "tags": sn.get("tags") or [], "topic_categories": td.get("topicCategories") or [],
            "thumbnails": {k: v.get("url") for k, v in (sn.get("thumbnails") or {}).items()},
            "live_status": sn.get("liveBroadcastContent"), "was_live": ls is not None,
            "made_for_kids": st.get("madeForKids"), "synthetic_media": st.get("containsSyntheticMedia"),
            "privacy": st.get("privacyStatus"), "embeddable": st.get("embeddable"),
            "public_stats_viewable": st.get("publicStatsViewable"),
            "views": _int(stats, "viewCount"), "likes": _int(stats, "likeCount"), "comments": _int(stats, "commentCount"),
            "details": True, "observed_at": observed}


def parse_channel(item, observed):
    sn, st = item.get("snippet") or {}, item.get("statistics") or {}
    cd, td, br = item.get("contentDetails") or {}, item.get("topicDetails") or {}, item.get("brandingSettings") or {}
    hidden = bool(st.get("hiddenSubscriberCount"))
    return {"id": item.get("id"), "title": sn.get("title"), "description": sn.get("description"),
            "published_at": sn.get("publishedAt"), "country": sn.get("country"),
            "subscribers": None if hidden else _int(st, "subscriberCount"),
            "subs_rounded": True,      # the API rounds subscriber counts to 3 significant figures
            "hidden_subs": hidden, "total_views": _int(st, "viewCount"), "video_count": _int(st, "videoCount"),
            "uploads_playlist": (cd.get("relatedPlaylists") or {}).get("uploads"),
            "topic_categories": td.get("topicCategories") or [],
            "branding": {"keywords": (br.get("channel") or {}).get("keywords"),
                         "country": (br.get("channel") or {}).get("country")},
            "observed_at": observed}


def _batches(ids, n=50):
    return [ids[i:i + n] for i in range(0, len(ids), n)]


def enrich(client, limit=800, now=None):
    """Fill in details for videos found by discovery (un-enriched first, then the stalest), then their channels.
    Calls are capped by max_video_detail_calls_per_run / max_channel_detail_calls_per_run."""
    c = research.cfg()
    t = _now_iso(now)
    vpath, cpath, spath = research.DIR / "videos.json", research.DIR / "channels.json", research.DIR / "snapshots.jsonl"
    s = {"videos_requested": 0, "videos_updated": 0, "videos_missing": 0, "channels_updated": 0, "video_calls": 0,
         "channel_calls": 0, "stopped": None, "dry_run": client.dry_run}
    with cache.locked(vpath):
        videos, channels = cache.read_json(vpath, {}), cache.read_json(cpath, {})
        order = sorted(videos.values(), key=lambda v: (v.get("details", False), v.get("observed_at") or ""))
        ids = [v["id"] for v in order if not v.get("removed")][:int(limit)]
        batches = _batches(ids)[:int(c["max_video_detail_calls_per_run"])]
        s["videos_requested"] = sum(len(b) for b in batches)
        fresh = []
        try:
            for b in batches:
                resp, hit = client.videos(b)
                if resp is None:
                    continue
                s["video_calls"] += 1
                got = set()
                for it in resp.get("items", []):
                    if it["id"] in videos:
                        videos[it["id"]].update(parse_video(it, t, c))
                        videos[it["id"]].pop("removed", None)
                        got.add(it["id"])
                        fresh.append(it["id"])
                for vid in set(b) - got:                 # private / deleted / unavailable
                    videos[vid]["removed"] = True
                    s["videos_missing"] += 1
                s["videos_updated"] += len(got)
            need = [cid for cid in dict.fromkeys(v.get("channel_id") for v in videos.values())
                    if cid and (cid not in channels or channels[cid].get("observed_at", "") < _hours_ago(now, c["stats_cache_hours"]))]
            for b in _batches(need)[:int(c["max_channel_detail_calls_per_run"])]:
                resp, hit = client.channels(b)
                if resp is None:
                    continue
                s["channel_calls"] += 1
                for it in resp.get("items", []):
                    channels[it["id"]] = parse_channel(it, t)
                    s["channels_updated"] += 1
        except quota.QuotaExceeded as e:
            s["stopped"] = str(e)
        if not client.dry_run:
            for vid in fresh:
                v = videos[vid]
                cache.append_jsonl(spath, {"video_id": vid, "t": t, "views": v["views"], "likes": v["likes"],
                                           "comments": v["comments"],
                                           "subs": (channels.get(v.get("channel_id")) or {}).get("subscribers")})
            cache.write_json(vpath, videos)
            cache.write_json(cpath, channels)
    if client.dry_run:
        s["would_call"] = len(client.planned)
        s["would_cost_units"] = sum(p["units"] for p in client.planned)
    return s


def _hours_ago(now, h):
    return _now_iso((now or datetime.datetime.now(UTC)) - datetime.timedelta(hours=float(h)))
