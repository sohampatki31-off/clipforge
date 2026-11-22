"""Source scout: find long YouTube videos worth clipping BEFORE downloading anything.
Per video it runs a checklist; the heart of it is the comment spikes: viewers write "12:34 😂" under the moments they loved,
so clusters of timestamps (weighted by likes) show where the real moments are and how many clips a video can give.
Only reads public data through the YouTube Data API (about 1 quota unit per call, a full scan is roughly 100-200 units).
It never downloads, posts or edits anything. Whether a streamer allows clipping can't be checked by a program: the report marks
that as "you check" for every video.
    python -m clipforge.scout [--days 21] [--max-per-channel 10] [--channels @MrBeast,@KaiCenat]
Writes data/scout/candidates.json and candidates.md."""
import argparse, datetime, json, math, re, statistics, sys
from . import config, youtube

DIR = config.DATA / "scout"
DEFAULT_CHANNELS = {
    "en": ["@MrBeast", "@IShowSpeed", "@KaiCenat", "@xQc", "@Jynxzi", "@ludwig", "@CaseOh_", "@Markiplier", "@PewDiePie"],
    "hi": ["@CarryMinati", "@CarryisLive", "@TechnoGamerzOfficial", "@TriggeredInsaan", "@TotalGaming093", "@MythPat",
           "@FukraInsaan", "@ScoutOP", "@S8UL", "@ElvishYadav"],
}
DEFAULTS = {"max_age_days": 21, "max_per_channel": 10, "min_minutes": 15, "min_subs": 1_000_000, "min_views": 200_000,
            "min_comments": 150, "comment_pages": 2, "bin_s": 30, "min_cluster_comments": 3, "min_cluster_likes": 30,
            "min_clusters": 3, "min_spike_ratio": 3.0, "min_gap_s": 120}
STAMP = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)(?![\d:])")
REACT = re.compile(r"lol|lmao|haha|😂|🤣|💀|😭|wtf|omg|insane|crazy|clip|funny|dead|scream|crash|cry|"
                   r"हंस|पागल|हँस|bhai|bro\b|op\b|sahi|mast|kya\b", re.I)
BAD_TITLE = re.compile(r"official (music )?video|official audio|lyric|trailer|teaser|sponsor|#ad\b|live now|premiere", re.I)
OK_CATEGORIES = {"20", "22", "23", "24", "17", "19", "28"}          # gaming, people & blogs, comedy, entertainment, sports, travel, tech
_units = {"n": 0}


def cfg():
    return {**DEFAULTS, **(config.load().get("scout") or {})}


def _yt():
    return youtube._yt()


def _iso_secs(s):
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", s or "")
    if not m:
        return 0
    d, h, mi, sec = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + sec


def _call(req):
    _units["n"] += 1
    return req.execute()


def resolve(handles, log=print):
    """handle -> {id, title, subs, uploads} (cached in data/scout/channels.json)."""
    DIR.mkdir(parents=True, exist_ok=True)
    cache_f = DIR / "channels.json"
    cache = json.loads(cache_f.read_text(encoding="utf-8")) if cache_f.exists() else {}
    out = {}
    for h in handles:
        if h in cache:
            out[h] = cache[h]
            continue
        try:
            r = _call(_yt().channels().list(part="snippet,statistics,contentDetails", forHandle=h))
            it = (r.get("items") or [None])[0]
            if not it:
                log(f"  channel not found: {h}")
                continue
            out[h] = cache[h] = {"id": it["id"], "title": it["snippet"]["title"],
                                 "subs": int(it["statistics"].get("subscriberCount", 0)),
                                 "uploads": it["contentDetails"]["relatedPlaylists"]["uploads"],
                                 "lang": it["snippet"].get("defaultLanguage")}
        except Exception as e:
            log(f"  could not resolve {h}: {str(e)[:100]}")
    cache_f.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return out


def recent_ids(ch, days, n):
    r = _call(_yt().playlistItems().list(part="contentDetails", playlistId=ch["uploads"], maxResults=min(50, max(n * 3, 15))))
    cut = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    ids = []
    for it in r.get("items", []):
        pub = datetime.datetime.fromisoformat(it["contentDetails"]["videoPublishedAt"].replace("Z", "+00:00"))
        if pub >= cut:
            ids.append(it["contentDetails"]["videoId"])
    return ids[:n * 2]


def details(ids):
    out = {}
    for i in range(0, len(ids), 50):
        r = _call(_yt().videos().list(part="snippet,contentDetails,statistics,status,liveStreamingDetails", id=",".join(ids[i:i + 50])))
        for v in r.get("items", []):
            out[v["id"]] = v
    return out


def comments(vid, pages):
    """Top comments (relevance order): [{text, likes}]. [] if comments are off."""
    items, tok = [], None
    for _ in range(pages):
        try:
            r = _call(_yt().commentThreads().list(part="snippet", videoId=vid, order="relevance", maxResults=100,
                                                  textFormat="plainText", pageToken=tok))
        except Exception as e:
            if "commentsDisabled" in str(e) or "disabled comments" in str(e):
                return None
            raise
        for it in r.get("items", []):
            s = it["snippet"]["topLevelComment"]["snippet"]
            items.append({"text": s.get("textDisplay") or "", "likes": int(s.get("likeCount", 0))})
        tok = r.get("nextPageToken")
        if not tok:
            break
    return items


def spikes(cmts, duration_s, c):
    """Clusters of timestamp comments: [{t, n, likes, weight, quotes}], strongest first."""
    pts = []
    for cm in cmts:
        found = list(STAMP.finditer(cm["text"]))
        for mt in found:
            h, m, s = mt.groups()
            t = int(h or 0) * 3600 + int(m) * 60 + int(s)
            if 5 <= t <= duration_s - 5:
                # a comment that lists many timestamps ("moment lists") is shared out between them instead of counting in full for each
                w = (1 + math.log1p(cm["likes"])) / max(1.0, len(found) ** 0.5)
                tail = STAMP.sub("", cm["text"][mt.end():mt.end() + 90])        # what the viewer says right after this timestamp
                pts.append((t, w, {"likes": cm["likes"], "text": tail or STAMP.sub("", cm["text"])}, cm))
    pts.sort(key=lambda p: p[0])
    clusters, cur = [], []
    for p in pts:
        if cur and p[0] - cur[-1][0] > c["bin_s"]:
            clusters.append(cur)
            cur = []
        cur.append(p)
    if cur:
        clusters.append(cur)
    out = []
    for cl in clusters:
        uniq = {id(p[3]): p for p in cl}.values()                        # each comment counted once per cluster
        likes = sum(p[2]["likes"] for p in uniq)
        n = len(uniq)
        quotes = [re.sub(r"\s+", " ", p[2]["text"]).strip(" -:,.")[:80] for p in sorted(uniq, key=lambda p: -p[2]["likes"])]
        out.append({"t": int(statistics.median(p[0] for p in cl)), "n": n, "likes": likes, "weight": round(sum(p[1] for p in cl), 1),
                    "quotes": [q for q in quotes if len(q) > 3][:2]})
    out.sort(key=lambda x: -x["weight"])
    return out


def evaluate(v, ch, cmts, known, c):
    """Checklist for one video. Returns (checks, spikes, score). Each check: (name, passed, note)."""
    sn, cd, st, ss = v["snippet"], v["contentDetails"], v.get("statistics", {}), v.get("status", {})
    dur = _iso_secs(cd.get("duration"))
    views, ncom = int(st.get("viewCount", 0)), int(st.get("commentCount", 0))
    pub = datetime.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
    age_d = (datetime.datetime.now(datetime.timezone.utc) - pub).total_seconds() / 86400
    sp = spikes(cmts or [], dur, c) if cmts is not None else []
    good = [s for s in sp if s["n"] >= c["min_cluster_comments"] or s["likes"] >= c["min_cluster_likes"]]
    far = []                                              # strong spikes that are far enough apart to give separate clips
    for s in good:
        if all(abs(s["t"] - o["t"]) >= c["min_gap_s"] for o in far):
            far.append(s)
    med = statistics.median([s["weight"] for s in sp]) if sp else 0
    ratio = (good[0]["weight"] / med) if good and med else 0
    react = (sum(1 for x in (cmts or []) if REACT.search(x["text"])) / len(cmts)) if cmts else 0
    lang = (sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or ch.get("lang") or "?")[:2]
    checks = [
        ("Big channel", ch["subs"] >= c["min_subs"], f"{ch['subs']:,} subscribers"),
        ("Fresh", age_d <= c["max_age_days"], f"{age_d:.0f} days old"),
        ("Long source", dur >= c["min_minutes"] * 60, f"{dur // 60} min"),
        ("Real audience", views >= c["min_views"], f"{views:,} views"),
        ("Not live / premiere", sn.get("liveBroadcastContent", "none") == "none", sn.get("liveBroadcastContent", "none")),
        ("Comments on and plenty", cmts is not None and ncom >= c["min_comments"], "comments off" if cmts is None else f"{ncom:,} comments"),
        ("Enough spike moments", len(far) >= c["min_clusters"], f"{len(far)} separate moments (>= {c['min_clusters']} needed)"),
        ("Strong spike", ratio >= c["min_spike_ratio"], f"top moment {ratio:.1f}x the typical one"),
        ("Clippable format", sn.get("categoryId") in OK_CATEGORIES and not BAD_TITLE.search(sn["title"]), f"category {sn.get('categoryId')}"),
        ("Safe to use", not ss.get("madeForKids") and "ytRating" not in (cd.get("contentRating") or {}), "ok" if not ss.get("madeForKids") else "made for kids"),
        ("Not already ours", v["id"] not in known, "new" if v["id"] not in known else "already in a clipper"),
    ]
    score = round(min(len(far), 8) * 10 + min(ratio, 8) * 4 + react * 30 + math.log10(max(views, 1)) * 3
                  + (10 if v.get("liveStreamingDetails") else 0) - age_d * 0.3, 1)
    warns = []
    if dur > 8 * 3600:
        warns.append(f"very long ({dur // 3600} h): a big download, so clip only some sections")
    if lang == "hi":
        warns.append("Hindi: needs a multilingual speech model (clipops handles it; ClipForge's is English-only for now)")
    info = {"views": views, "comments": ncom, "minutes": dur // 60, "age_days": round(age_d, 1), "lang": lang,
            "reaction_share": round(react, 2), "stream_vod": bool(v.get("liveStreamingDetails")), "warnings": warns}
    return checks, far, sp, score, info


def known_ids():
    """YouTube ids already in ClipForge's library or in the other clipper (clipops)."""
    ids = set()
    for f in config.clips_dir().glob("*/meta.json"):
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
            ids.update(re.findall(r"(?:v=|youtu\.be/)([\w-]{11})", (m.get("source") or {}).get("url", "") or ""))
        except Exception:
            pass
    for f in (config.DATA / "sources").glob("*"):
        ids.add(f.stem[:11])
    try:
        import urllib.request
        for s in json.load(urllib.request.urlopen("http://localhost:8765/api/sources", timeout=5)):
            if s.get("video_id"):
                ids.add(s["video_id"])
    except Exception:
        pass
    return ids


def mmss(t):
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def run(days=None, max_per_channel=None, handles=None, log=print):
    c = cfg()
    if days:
        c["max_age_days"] = days
    if max_per_channel:
        c["max_per_channel"] = max_per_channel
    chans = resolve(handles or sum(DEFAULT_CHANNELS.values(), []), log)
    known = known_ids()
    rows, rejected = [], 0
    for h, ch in chans.items():
        try:
            ids = recent_ids(ch, c["max_age_days"], c["max_per_channel"])
            det = details(ids)
        except Exception as e:
            log(f"  {h}: {str(e)[:100]}")
            continue
        cand = [v for v in det.values() if _iso_secs(v["contentDetails"].get("duration")) >= c["min_minutes"] * 60
                and int(v.get("statistics", {}).get("viewCount", 0)) >= c["min_views"]
                and v["snippet"].get("liveBroadcastContent", "none") == "none"]
        cand.sort(key=lambda v: -int(v["statistics"].get("viewCount", 0)))
        log(f"{h}: {len(ids)} recent, {len(cand)} long enough with views")
        for v in cand[:c["max_per_channel"]]:
            try:
                cm = comments(v["id"], int(c["comment_pages"]))
            except Exception as e:
                log(f"    comments failed for {v['id']}: {str(e)[:80]}")
                continue
            checks, far, sp, score, info = evaluate(v, ch, cm, known, c)
            rows.append({"id": v["id"], "url": f"https://www.youtube.com/watch?v={v['id']}", "title": v["snippet"]["title"],
                         "channel": ch["title"], "handle": h, "score": score, "qualified": all(ok for _, ok, _ in checks),
                         "checks": [{"name": n, "ok": ok, "note": note} for n, ok, note in checks], "info": info,
                         "moments": [{"t": s["t"], "at": mmss(s["t"]), "comments": s["n"], "likes": s["likes"], "quotes": s["quotes"]} for s in far[:8]]})
    rows.sort(key=lambda r: (not r["qualified"], -r["score"]))
    DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    (DIR / "candidates.json").write_text(json.dumps({"at": stamp, "units": _units["n"], "videos": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    (DIR / "candidates.md").write_text(report(rows, stamp), encoding="utf-8")
    return rows


def report(rows, stamp):
    q = [r for r in rows if r["qualified"]]
    L = ["# Clip source scout", f"Scanned {stamp}. API units used: {_units['n']}. Qualified: {len(q)} of {len(rows)} checked.", "",
         "Permission to clip each channel is NOT checked by the program: confirm it yourself before approving.", ""]
    for title, group in (("Qualified (passed every automatic check)", q), ("Near misses (failed at least one check)", [r for r in rows if not r["qualified"]][:12])):
        L += [f"## {title}", ""]
        for i, r in enumerate(group, 1):
            fails = [f"{x['name']}: {x['note']}" for x in r["checks"] if not x["ok"]]
            L += [f"### {i}. {r['title']}", f"{r['channel']} | {r['info']['views']:,} views | {r['info']['minutes']} min | {r['info']['age_days']} days old | "
                  f"language {r['info']['lang']}{' | stream replay' if r['info']['stream_vod'] else ''} | score {r['score']}", r["url"]]
            if fails:
                L.append("Failed: " + "; ".join(fails))
            for w in r["info"].get("warnings", []):
                L.append("Note: " + w)
            for m in r["moments"][:5]:
                L.append(f"- {m['at']} ({m['comments']} comments, {m['likes']} likes): {' / '.join(m['quotes'])}")
            L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int)
    ap.add_argument("--max-per-channel", type=int)
    ap.add_argument("--channels")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    rows = run(a.days, a.max_per_channel, a.channels.split(",") if a.channels else None)
    print(f"\n{sum(r['qualified'] for r in rows)} qualified of {len(rows)} checked; {_units['n']} API units used")
    print("report:", DIR / "candidates.md")
