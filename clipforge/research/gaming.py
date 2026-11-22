"""General-gaming Shorts overview (not GTA). Reads what the 'gaming' query pack found, ranks the breakout videos and writes
data/research/gaming_report.md. Read-only on disk: no network, no API quota. The GTA analysis ignores these videos
(patterns.without_gaming_only), so this report is the only place they show up."""
import datetime, re, statistics
import clipforge.research as research
from . import cache

HASHTAG = re.compile(r"#\w+")


def _gaming_ids(videos):
    return {i for i, v in videos.items() if any(q.get("pack") == "gaming" for q in v.get("queries", []))}


def _hashtags(v):
    return list(dict.fromkeys(t.lower() for t in HASHTAG.findall(f"{v.get('title') or ''} {v.get('description') or ''}")))


def top(n=15, d=None):
    """Top n scored gaming Shorts by breakout score, plus simple aggregates over all scored gaming Shorts."""
    d = d or research.DIR
    videos, res = cache.read_json(d / "videos.json", {}), cache.read_json(d / "scores.json", {})
    ids = [i for i in _gaming_ids(videos) if i in res and res[i].get("status") != "excluded"]
    rows = []
    for i in ids:
        v, r = videos[i], res[i]
        tags = _hashtags(v)
        rows.append({"id": i, "title": v.get("title"), "channel": v.get("channel_title"), "views": r.get("views"),
                     "views_per_hour": round(r.get("views_per_hour") or 0, 1), "score": round(r.get("breakout_score") or 0, 1),
                     "status": r.get("status"), "duration_s": v.get("duration_s"), "age_hours": round(r.get("age_hours") or 0),
                     "hashtags": tags, "n_tags": len(v.get("tags") or []), "url": f"https://www.youtube.com/shorts/{i}"})
    rows.sort(key=lambda x: (-x["score"], -(x["views"] or 0)))
    med = lambda xs: statistics.median(xs) if xs else None
    win = [x for x in rows if x["status"] == "winner"]
    agg = {"scored_gaming_videos": len(rows), "winners": len(win),
           "median_hashtags_all": med([len(x["hashtags"]) for x in rows]),
           "median_hashtags_winners": med([len(x["hashtags"]) for x in win]),
           "median_duration_winners_s": med([x["duration_s"] for x in win if x["duration_s"]]),
           "median_duration_all_s": med([x["duration_s"] for x in rows if x["duration_s"]])}
    return rows[:n], agg


def write(n=15, d=None):
    d = d or research.DIR
    rows, agg = top(n, d)
    out = d / "gaming_report.md"
    L = ["# General gaming Shorts: what is breaking out (not GTA)",
         f"Written {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%MZ')}. Correlations from public data, not causes.", "",
         f"- Scored gaming Shorts: {agg['scored_gaming_videos']}, winners: {agg['winners']}",
         f"- Median hashtags: all {agg['median_hashtags_all']}, winners {agg['median_hashtags_winners']}",
         f"- Median length (s): all {agg['median_duration_all_s']}, winners {agg['median_duration_winners_s']}", "",
         "| # | title | channel | views | views/h | length | hashtags | status |", "|---|---|---|---|---|---|---|---|"]
    for k, x in enumerate(rows, 1):
        title = (x["title"] or "").replace("|", "/")[:70]
        L.append(f"| {k} | [{title}]({x['url']}) | {(x['channel'] or '')[:24]} | {x['views']} | {x['views_per_hour']} | "
                 f"{x['duration_s']} | {' '.join(x['hashtags'][:4])} | {x['status']} |")
    if not rows:
        L.append("| | no scored gaming videos yet: run `python -m clipforge.research discover --pack gaming`, then `enrich` and `score` | | | | | | |")
    tmp = out.with_suffix(".tmp")             # write then replace, so a reader never sees half a file
    tmp.write_text("\n".join(L) + "\n", encoding="utf-8")
    tmp.replace(out)
    return out
