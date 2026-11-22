"""Own-channel feedback loop. For every published clip we keep the metadata choices (playbook version, title formula, hook, ...)
and metric snapshots at 1h, 6h, 24h, 72h, 7d and 30d after it went public. Playbook changes are only proposed from enough
measured clips, never from one outlier, and are applied only on request (`feedback --apply`) through the validated playbook writer.
Uses videos.list (1 unit per 50 clips) on our own uploads; never search, never any write to YouTube."""
import datetime, json, math, statistics
import clipforge.research as research
from . import cache, playbook

UTC = datetime.timezone.utc
HORIZONS = [("1h", 1), ("6h", 6), ("24h", 24), ("72h", 72), ("7d", 168), ("30d", 720)]
PROMOTE_DIFF = 0.5            # difference in median log1p(views) (about 1.65x views)
OUTLIER_SHARE = 0.5           # one clip holding more than half of a group's views = outlier-dominated, not evidence
PATTERN_KEYS = ("title_formula", "hook_type", "exploration")


def _t(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def tolerance(h):
    """How late (hours) a snapshot may be and still count for its horizon."""
    return max(0.5, 0.5 * h)


def _paths():
    d = research.DIR
    return d / "own_clips.json", d / "own_snapshots.jsonl", d / "experiments.jsonl"


def log_experiment(entry, now=None):
    cache.append_jsonl(_paths()[2], {"at": _iso(now or datetime.datetime.now(UTC)), **entry})


def _clip_record(clip, published_at, now):
    """What we remember about a clip's metadata choices, captured the first time we see it live."""
    src = clip.get("source") or {}
    return {"clip_id": clip["id"], "youtube_id": clip["youtube_id"], "first_seen": _iso(now), "published_at": published_at,
            "playbook_version": clip.get("playbook_version"), "playbook_source": clip.get("playbook_source"),
            "title": clip.get("title"), "title_formula": clip.get("title_formula"), "hook_type": clip.get("hook_type"),
            "exploration": clip.get("exploration"), "duration": clip.get("duration"),
            "source": {"title": src.get("title"), "channel": src.get("channel")}, "hashtags": clip.get("hashtags"),
            "tags": clip.get("tags"), "score": clip.get("score"), "metadata_source": clip.get("metadata_source"),
            "horizons": {}}


def advance(rec, stats, now):
    """Record every horizon that is now due. Returns the list of horizons recorded or marked missed."""
    done = []
    age = (now - _t(rec["published_at"])).total_seconds() / 3600
    for name, h in HORIZONS:
        if name in rec["horizons"]:
            continue
        if age < h:
            break
        late = age - h
        if late > tolerance(h):
            rec["horizons"][name] = {"missed": True, "late_h": round(late, 1)}
        else:
            rec["horizons"][name] = {"t": _iso(now), "age_h": round(age, 2), "late_h": round(late, 2), "views": stats["views"],
                                     "likes": stats["likes"], "comments": stats["comments"]}
        done.append(name)
    return done


def _stats(item):
    s = item.get("statistics") or {}
    f = lambda k: int(s[k]) if k in s else None
    return {"views": f("viewCount") or 0, "likes": f("likeCount"), "comments": f("commentCount")}


def refresh(client, clips=None, now=None):
    """Snapshot every live (public) clip of ours. `clips` defaults to the clip store. Returns a summary."""
    now = now or datetime.datetime.now(UTC)
    state_p, snap_p, _ = _paths()
    if clips is None:
        from .. import store
        clips = store.all_clips()
    mine = {c["youtube_id"]: c for c in clips if c.get("youtube_id")}
    s = {"clips_with_youtube_id": len(mine), "calls": 0, "live": 0, "not_public": 0, "missing": 0, "recorded": {}, "dry_run": client.dry_run}
    with cache.locked(state_p):
        state = cache.read_json(state_p, {})
        ids = sorted(mine)
        for i in range(0, len(ids), 50):
            resp, _hit = client.videos_own(ids[i:i + 50])
            if resp is None:
                continue
            s["calls"] += 1
            got = set()
            for it in resp.get("items", []):
                vid = it["id"]
                got.add(vid)
                if (it.get("status") or {}).get("privacyStatus") != "public":
                    s["not_public"] += 1               # scheduled/private/unlisted: the clock has not started
                    continue
                s["live"] += 1
                st = _stats(it)
                rec = state.setdefault(vid, _clip_record(mine[vid], it["snippet"]["publishedAt"], now))
                rec["published_at"] = it["snippet"]["publishedAt"]
                cache.append_jsonl(snap_p, {"youtube_id": vid, "clip_id": rec["clip_id"], "t": _iso(now), **st})
                done = advance(rec, st, now)
                if done:
                    s["recorded"][rec["clip_id"]] = done
            s["missing"] += len(set(ids[i:i + 50]) - got)
        s["tracked"] = len(state)
        if not client.dry_run:
            cache.write_json(state_p, state)
    if client.dry_run:
        s["would_call"] = len(client.planned)
        s["would_cost_units"] = sum(p["units"] for p in client.planned)
    return s


# ---- analysis --------------------------------------------------------------------------------------------------------
def measured(state, horizon):
    return [r for r in state.values() if horizon in r["horizons"] and not r["horizons"][horizon].get("missed")]


def _views(rec, horizon):
    return rec["horizons"][horizon]["views"]


def _group(recs, horizon):
    v = [_views(r, horizon) for r in recs]
    return {"n": len(v), "median_log_views": round(statistics.median(math.log1p(x) for x in v), 3),
            "median_views": statistics.median(v), "outlier_dominated": sum(v) > 0 and max(v) / sum(v) > OUTLIER_SHARE}


def analyze(state, c=None):
    c = c or research.cfg()
    hz, min_total, min_pat = c["feedback_horizon"], int(c["feedback_min_clips"]), int(c["feedback_min_pattern"])
    ms = measured(state, hz)
    out = {"horizon": hz, "measured_clips": len(ms), "tracked_clips": len(state), "min_clips": min_total,
           "min_pattern": min_pat, "patterns": [], "proposals": [],
           "arms": {"playbook": None, "baseline": None, "exploration": None, "exploit": None}}
    if not ms:
        return out
    base = [r for r in ms if not r.get("playbook_version")]
    pb = [r for r in ms if r.get("playbook_version")]
    expl = [r for r in ms if r.get("exploration") is True]
    exploit = [r for r in ms if r.get("exploration") is False]
    for k, g in (("baseline", base), ("playbook", pb), ("exploration", expl), ("exploit", exploit)):
        out["arms"][k] = _group(g, hz) if g else None
    for key in PATTERN_KEYS:
        for val in sorted({r.get(key) for r in ms if r.get(key) is not None}, key=str):
            grp = [r for r in ms if r.get(key) == val]
            rest = [r for r in ms if r.get(key) != val]
            g = _group(grp, hz)
            ref = statistics.median(math.log1p(_views(r, hz)) for r in rest) if len(rest) >= 3 else None
            diff = None if ref is None else round(g["median_log_views"] - ref, 3)
            gate = len(ms) >= min_total or g["n"] >= min_pat
            row = {"key": key, "value": val, **g, "diff_vs_rest": diff, "gate_open": gate}
            row["verdict"] = ("insufficient" if g["n"] < min_pat or diff is None else "outlier_dominated" if g["outlier_dominated"]
                              else "promote" if diff >= PROMOTE_DIFF else "demote" if diff <= -PROMOTE_DIFF else "neutral")
            out["patterns"].append(row)
            if gate and row["verdict"] in ("promote", "demote") and key in ("title_formula", "hook_type"):
                out["proposals"].append({"key": key, "value": val, "action": row["verdict"], "n": g["n"], "diff_vs_rest": diff})
    return out


def apply(analysis, now=None, c=None):
    """Write a new playbook version with the proposals applied (promote: add/annotate the rule; demote: drop it and ban it).
    Refuses when there are no proposals. Goes through playbook.write (validated, history kept)."""
    now = now or datetime.datetime.now(UTC)
    if not analysis["proposals"]:
        return {"applied": False, "reason": "no proposals pass the gate (needs enough measured clips and a non-outlier pattern)"}
    pb, src = playbook.load(c)
    pb = json.loads(json.dumps(pb))
    pb["playbook_version"] = _iso(now)
    for p in analysis["proposals"]:
        ev = {"n": p["n"], "diff_vs_rest": p["diff_vs_rest"], "horizon": analysis["horizon"]}
        if p["key"] == "title_formula":
            rid = f"title.{p['value']}"
            rules = pb["title_formulas"]
            hit = next((r for r in rules if r.get("id") == rid), None)
            if p["action"] == "promote":
                if hit is None and p["value"] in playbook.FORMULA_TEXT:
                    hit = playbook._rule(rid, playbook.FORMULA_TEXT[p["value"]])
                    rules.append(hit)
                if hit is not None:
                    hit["own_evidence"] = ev
            else:
                pb["title_formulas"] = [r for r in rules if r.get("id") != rid]
                pb["metadata_bans"].append(f"title formula '{p['value']}' (underperformed on our channel, n={p['n']})")
        else:
            rid = f"hook.{p['value']}"
            rules = pb["hook_patterns"]
            hit = next((r for r in rules if r.get("id") == rid), None)
            if p["action"] == "promote":
                if hit is None:
                    hit = playbook._rule(rid, str(p["value"]))
                    rules.append(hit)
                hit["own_evidence"] = ev
            else:
                pb["hook_patterns"] = [r for r in rules if r.get("id") != rid]
    if not pb["title_formulas"]:
        pb["title_formulas"] = json.loads(json.dumps(playbook.DEFAULT_PLAYBOOK["title_formulas"]))
    pb["metadata_bans"] = playbook._dedupe(pb["metadata_bans"])
    pb["own_feedback"] = {"applied_at": _iso(now), "measured_clips": analysis["measured_clips"], "horizon": analysis["horizon"],
                          "proposals": analysis["proposals"], "base_source": src}
    path = playbook.write(pb, c)
    log_experiment({"type": "playbook_update", "playbook_version": pb["playbook_version"], "proposals": analysis["proposals"],
                    "measured_clips": analysis["measured_clips"]}, now)
    return {"applied": True, "playbook_version": pb["playbook_version"], "path": str(path), "proposals": analysis["proposals"]}


def run(do_apply=False, dry_run=False, now=None, c=None):
    state = cache.read_json(_paths()[0], {})
    an = analyze(state, c)
    out = {"analysis": an}
    if do_apply:
        out["apply"] = {"applied": False, "dry_run": True, "would_apply": an["proposals"]} if dry_run else apply(an, now, c)
    return out
