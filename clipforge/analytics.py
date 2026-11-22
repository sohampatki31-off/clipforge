"""Live view counts for YouTube and Instagram. Refreshed every 5 minutes in the background; the history is kept so the
Analytics tab can draw a trend line. YouTube: videos.list (1 quota unit per 50 videos). Instagram: Graph API insights."""
import datetime, json, threading, time
from . import config, store, youtube, instagram

F = config.DATA / "analytics.json"
TTL = 300
_lock = threading.Lock()
_cache = {"at": 0.0, "data": None}


def _history():
    try:
        return json.loads(F.read_text(encoding="utf-8"))
    except Exception:
        return []


def _yt_stats(ids):
    out, err = {}, None
    if not ids:
        return out, err
    if not youtube.authed():
        return out, "YouTube not connected"
    try:
        yt = youtube._yt()
        ids = list(ids)
        for i in range(0, len(ids), 50):
            r = yt.videos().list(part="statistics,status", id=",".join(ids[i:i + 50])).execute()
            for v in r.get("items", []):
                s = v.get("statistics", {})
                out[v["id"]] = {"views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                                "comments": int(s.get("commentCount", 0)), "privacy": v.get("status", {}).get("privacyStatus"),
                                "publish_at": v.get("status", {}).get("publishAt")}
    except Exception as e:
        err = str(e)[:200]
    return out, err


def _collect():
    clips = store.all_clips()
    yt_ids = {c["youtube_id"] for c in clips if c.get("youtube_id")}
    yts, yt_err = _yt_stats(yt_ids)
    rows, ig_err = [], None
    for c in clips:
        y, ig = yts.get(c.get("youtube_id"), {}), {}
        if c.get("instagram_id"):
            ig = instagram.stats(c["instagram_id"])
            ig_err = ig_err or ig.get("error")
        if not (c.get("youtube_id") or c.get("instagram_id")):
            continue
        rows.append({"id": c["id"], "title": c["title"], "yt_url": c.get("youtube_url"), "yt_views": y.get("views"),
                     "yt_likes": y.get("likes"), "yt_comments": y.get("comments"), "yt_privacy": y.get("privacy"),
                     "yt_publish_at": y.get("publish_at"), "ig_url": c.get("instagram_url"), "ig_views": ig.get("views"),
                     "ig_likes": ig.get("likes"), "ig_comments": ig.get("comments")})
    s = lambda k: sum(r[k] or 0 for r in rows)
    tot = {"yt_views": s("yt_views"), "yt_likes": s("yt_likes"), "yt_comments": s("yt_comments"),
           "ig_views": s("ig_views"), "ig_likes": s("ig_likes"), "ig_comments": s("ig_comments")}
    return {"at": datetime.datetime.now().isoformat(timespec="seconds"), "totals": tot, "clips": rows,
            "yt_error": yt_err, "ig_error": ig_err, "ig_configured": instagram.configured(), "ttl": TTL}


def refresh(force=False):
    with _lock:
        if not force and _cache["data"] and time.time() - _cache["at"] < TTL:
            return _cache["data"]
        d = _collect()
        h = (_history() + [{"t": d["at"], "yt": d["totals"]["yt_views"], "ig": d["totals"]["ig_views"]}])[-600:]
        F.write_text(json.dumps(h), encoding="utf-8")
        d["history"] = h
        _cache.update(at=time.time(), data=d)
        return d


def get():
    d = _cache["data"]
    if d and time.time() - _cache["at"] < TTL:
        return d
    return refresh()


def loop():
    while True:
        try:
            refresh()
        except Exception as e:
            print("analytics refresh failed:", e)
        time.sleep(TTL)


def start():
    threading.Thread(target=loop, daemon=True).start()
