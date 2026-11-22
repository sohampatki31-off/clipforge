"""Breakout scoring. Never ranks by lifetime views: velocity, channel-relative lift, subscriber efficiency and engagement
are each turned into percentiles inside a comparable cohort (same age and duration bucket) and blended.
Pure functions over the stored records, so tests run on a synthetic dataset."""
import datetime, math, re, statistics
import clipforge.research as research
from . import cache

UTC = datetime.timezone.utc
AGE_BUCKETS = [(6, "0-6h"), (24, "6-24h"), (72, "1-3d"), (168, "3-7d"), (720, "7-30d")]
DUR_BUCKETS = [(20, "10-20s"), (40, "21-40s"), (90, "41-90s"), (180, "91-180s")]
SUB_BANDS = [(10_000, "<10k"), (100_000, "10k-100k"), (1_000_000, "100k-1M")]
WEIGHTS = {"log_velocity": .30, "channel_lift": .25, "subscriber_efficiency": .20,
           "engagement_rate": .10, "comment_rate": .10, "like_rate": .05}
ENGAGEMENT_KEYS = ("engagement_rate", "comment_rate", "like_rate")
MIN_COHORT = 8
MIN_VIEWS_FOR_ENGAGEMENT = 20
PROVISIONAL_HOURS = 6
MATURE_HOURS = 48
WINNER_SCORE, LOSER_SCORE, WINNER_Z = 80, 30, 1.5


def _t(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))


def age_hours(published, observed):
    return max((_t(observed) - _t(published)).total_seconds() / 3600, 1 / 6)


def _bucket(x, table, last):
    for lim, name in table:
        if x <= lim:
            return name
    return last


def age_bucket(h):
    return _bucket(h, AGE_BUCKETS, "30d+")


def duration_bucket(s):
    return _bucket(s, DUR_BUCKETS, "180s+")


def sub_band(subs):
    return "unknown" if subs is None else _bucket(subs, SUB_BANDS, ">1M")


def percentile(value, population):
    """Mid-rank percentile 0-100 (ties share the middle), so identical values do not all score 100."""
    if not population:
        return 50.0
    below = sum(1 for x in population if x < value)
    equal = sum(1 for x in population if x == value)
    return 100.0 * (below + 0.5 * equal) / len(population)


def norm_title(s):
    return re.sub(r"[^a-z0-9 ]+", "", (s or "").lower()).strip()


def base_metrics(v, subs, observed):
    views = v["views"] or 0
    age = age_hours(v["published_at"], observed)
    likes, comments = v.get("likes"), v.get("comments")
    out = {"age_hours": age, "views": views, "subscribers": subs, "subs_known": subs is not None,
           "views_per_hour": views / age, "log_velocity": math.log1p(views) / math.sqrt(age),
           "views_per_subscriber": views / max(subs or 0, 100),
           "subscriber_efficiency": math.log1p(views) - 0.60 * math.log1p(max(subs or 0, 100)) if subs is not None
           else math.log1p(views) - 0.60 * math.log1p(100)}
    out["like_rate"] = None if likes is None else likes / max(views, 1)
    out["comment_rate"] = None if comments is None else comments / max(views, 1)
    out["engagement_rate"] = None if likes is None or comments is None else (likes + comments) / max(views, 1)
    return out


def snapshot_rate(snaps):
    """Prefer measured growth: (views_now - views_previous) / hours between the last two snapshots."""
    pts = sorted((s for s in snaps if s.get("views") is not None), key=lambda s: s["t"])
    if len(pts) < 2:
        return None
    a, b = pts[-2], pts[-1]
    hours = (_t(b["t"]) - _t(a["t"])).total_seconds() / 3600
    return None if hours <= 0 else (b["views"] - a["views"]) / hours


def exclusion(v, seen):
    if v.get("removed"):
        return "removed_or_private"
    if not v.get("details"):
        return "not_enriched"
    if not v.get("short_like"):
        return "not_short_length"
    if v.get("live_status") in ("live", "upcoming"):
        return "live"
    if v.get("privacy") not in (None, "public"):
        return "not_public"
    if not v.get("title") or not v.get("published_at"):
        return "metadata_error"
    if v.get("views") is None:
        return "stats_hidden"
    key = (v.get("channel_id"), norm_title(v["title"]))
    if key in seen:
        return "duplicate"
    seen.add(key)
    return None


def _channel_lifts(rows):
    """channel_lift = log1p(views) - median log views of the channel's OTHER comparable videos.
    Baseline: same age+duration bucket if >=5 others, else channel median; channels with <8 videos use the subscriber-band median."""
    by_ch, by_band = {}, {}
    for r in rows:
        by_ch.setdefault(r["channel_id"], []).append(r)
        by_band.setdefault(r["sub_band"], []).append(r)
    for r in rows:
        lv = math.log1p(r["views"])
        mates = [x for x in by_ch[r["channel_id"]] if x is not r]
        if len(mates) + 1 >= 8:
            same = [math.log1p(x["views"]) for x in mates if (x["age_bucket"], x["duration_bucket"]) == (r["age_bucket"], r["duration_bucket"])]
            pool, r["lift_basis"] = (same, "channel_bucket") if len(same) >= 5 else ([math.log1p(x["views"]) for x in mates], "channel")
        else:
            pool = [math.log1p(x["views"]) for x in by_band[r["sub_band"]] if x is not r]
            r["lift_basis"] = "subscriber_band"
        r["channel_lift"] = lv - statistics.median(pool) if pool else 0.0


def _cohort(r, rows):
    """Smallest comparable group with >= MIN_COHORT videos: age+duration, then age, then everything."""
    for name, same in (("age+duration", lambda x: (x["age_bucket"], x["duration_bucket"]) == (r["age_bucket"], r["duration_bucket"])),
                       ("age", lambda x: x["age_bucket"] == r["age_bucket"]), ("all", lambda x: True)):
        grp = [x for x in rows if same(x)]
        if len(grp) >= MIN_COHORT or name == "all":
            return name, grp


def score_all(videos, channels, snapshots, observed, c=None):
    """videos/channels: {id: record}; snapshots: list of dicts. Returns {video_id: result}; excluded videos get a reason only."""
    c = c or research.cfg()
    snaps = {}
    for s in snapshots:
        snaps.setdefault(s["video_id"], []).append(s)
    out, rows, seen = {}, [], set()
    for vid in sorted(videos, key=lambda k: videos[k].get("first_seen") or ""):
        v = videos[vid]
        why = exclusion(v, seen)
        if why:
            out[vid] = {"id": vid, "status": "excluded", "reason": why}
            continue
        subs = (channels.get(v.get("channel_id")) or {}).get("subscribers")
        m = base_metrics(v, subs, observed)
        rate = snapshot_rate(snaps.get(vid, []))
        m.update(id=vid, channel_id=v.get("channel_id"), age_bucket=age_bucket(m["age_hours"]),
                 duration_bucket=duration_bucket(v["duration_s"]), sub_band=sub_band(subs),
                 snapshot_views_per_hour=rate, views_per_hour=rate if rate is not None else m["views_per_hour"])
        rows.append(m)
    _channel_lifts(rows)
    for r in rows:
        basis, grp = _cohort(r, rows)
        r["cohort"], r["cohort_size"] = basis, len(grp)
        parts, w = {}, {}
        for k, wt in WEIGHTS.items():
            if k in ENGAGEMENT_KEYS and (r["views"] < MIN_VIEWS_FOR_ENGAGEMENT or r[k] is None):
                continue                                   # too few views / hidden: do not interpret engagement
            pool = [x[k] for x in grp if x[k] is not None and (k not in ENGAGEMENT_KEYS or x["views"] >= MIN_VIEWS_FOR_ENGAGEMENT)]
            parts[k], w[k] = percentile(r[k], pool), wt
        r["breakout_score"] = sum(parts[k] * w[k] for k in parts) / sum(w.values())
        r["components"] = {k: round(p, 1) for k, p in parts.items()}
        lifts = [x["channel_lift"] for x in grp]
        sd = statistics.pstdev(lifts) if len(lifts) > 1 else 0.0
        r["lift_z"] = (r["channel_lift"] - statistics.mean(lifts)) / sd if sd > 0 else 0.0
        mature = r["age_hours"] >= float(c.get("mature_after_hours", MATURE_HOURS))
        if r["age_hours"] < PROVISIONAL_HOURS:
            r["status"] = "provisional"
        elif not mature:
            r["status"] = "immature"
        elif r["views"] >= MIN_VIEWS_FOR_ENGAGEMENT and (r["breakout_score"] >= WINNER_SCORE or r["lift_z"] >= WINNER_Z):
            r["status"] = "winner"
        elif r["breakout_score"] <= LOSER_SCORE:
            r["status"] = "loser"
        else:
            r["status"] = "middle"
        out[r["id"]] = r
    return out


def load_and_score(now=None, c=None):
    """Score everything on disk and write data/research/scores.json atomically."""
    d = research.DIR
    now = now or datetime.datetime.now(UTC)
    snaps = []
    try:
        import json
        snaps = [json.loads(l) for l in (d / "snapshots.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        pass
    res = score_all(cache.read_json(d / "videos.json", {}), cache.read_json(d / "channels.json", {}), snaps,
                    now.strftime("%Y-%m-%dT%H:%M:%SZ"), c)
    cache.write_json(d / "scores.json", res)
    return res


def summarize(res):
    counts = {}
    for r in res.values():
        k = r["status"] if r["status"] != "excluded" else "excluded:" + r["reason"]
        counts[k] = counts.get(k, 0) + 1
    return counts
