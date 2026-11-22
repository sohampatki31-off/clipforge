"""Pattern extraction: winners vs losers from the SAME cohort, as abstract features (formulas, hashtag/tag lift, length,
timing) with support counts. Output holds video IDs as evidence, never competitor titles or descriptions.
A pattern is a 'finding' only with >=5 videos from >=3 channels; everything else is a 'hypothesis' (correlation, not cause)."""
import datetime, re, statistics
import clipforge.research as research
from . import cache, scoring

STOP = set("the a an and or but if of to in on at for with is it this that was are be as i you we they he she my your so "
           "just like im its not do dont have has had what when how then than there their me his her from by into out up".split())
GAME_WORDS = {"gta", "6", "vi", "grand", "theft", "auto", "shorts", "short"}
ENTITIES = ["lucia", "jason", "vice city", "leonida", "rockstar", "cop", "cops", "police", "npc", "npcs", "trailer", "heist"]
EVENT_VERBS = ["crash", "crashed", "escape", "escaped", "chase", "chased", "shoot", "shot", "steal", "stole", "explode",
               "exploded", "fall", "fell", "arrest", "arrested", "jump", "jumped", "drive", "robbed", "rob", "fight", "die", "died"]
GENERIC_HASHTAGS = {"#shorts", "#short", "#youtubeshorts", "#gaming", "#viral", "#fyp", "#trending", "#foryou", "#subscribe",
                    "#funny", "#gamer", "#games", "#video", "#youtube", "#explore", "#shortvideo"}
RELEVANT_HINTS = ("gta", "vicecity", "rockstar", "lucia", "jason", "leonida")
FORMULAS = [
    ("belief_reversal", r"\b(thought|thinks|thinking|expected|assumed)\b.*(\.\.\.|…|\bbut\b|\bthen\b|\buntil\b)"),
    ("did_not_expect", r"\b(did not|didn'?t|never) (expect|see|saw|think|know)\b|\b(nobody|no one) (expected|saw)\b"),
    ("one_mistake_payoff", r"\b(one|1) (mistake|move|shot|decision)\b|\bmistake\b.*\b(turned|became|led)\b"),
    ("changes_everything", r"\bchanges? everything\b|\bgame.?changer\b"),
    ("reaction_when", r"\b(reaction|reacts?|reacting)\b|\bwhen (the|he|she|you|i|they|this)\b"),
    ("event_then_consequence", r"\.\.\.|…|\bthen\b|\bafter\b"),
    ("challenge_question", r"\bcan (i|you|we|he|she)\b|\bhow (long|many|fast)\b|\bchallenge\b"),
    ("question", r"\?"),
    ("hidden_secret", r"\b(hidden|secret|secrets|detail|details|easter egg|you missed)\b"),
    ("ranking_list", r"^\s*(top\s*)?\d+\b|\b\d+ (things|ways|secrets|details)\b"),
    ("pov_be_like", r"\bpov\b|\bbe like\b"),
]
HASHTAG = re.compile(r"#\w+", re.U)
MIN_VIDEOS, MIN_CHANNELS = 5, 3
NOTABLE = 1.5


def hashtags(text):
    return [h.lower() for h in HASHTAG.findall(text or "")]


def formula_of(title):
    t = (title or "").lower()
    for name, rx in FORMULAS:
        if re.search(rx, t):
            return name
    return "plain_label"


def curiosity_gap(title):
    t = (title or "").lower()
    if re.search(r"\.\.\.|…|\bthen\b|\bbut\b", t):
        return "reversal"
    if "?" in t:
        return "question"
    if re.search(r"\b(this|what happened|happened next|won'?t believe)\b", t):
        return "withheld"
    return "none"


def title_features(title):
    t = title or ""
    letters = [ch for ch in t if ch.isalpha()]
    low = t.lower()
    words = [w for w in re.findall(r"[a-z0-9']+", low) if w not in STOP and w not in GAME_WORDS]
    return {"length": len(t), "first_word": words[0] if words else None, "formula": formula_of(t),
            "curiosity_gap": curiosity_gap(t), "question": "?" in t, "exclaim": t.count("!"),
            "ellipsis": "..." in t or "…" in t,
            "caps_ratio": round(sum(ch.isupper() for ch in letters) / len(letters), 2) if letters else 0.0,
            "has_emoji": any(ord(ch) > 0x2190 for ch in t),
            "gta6": bool(re.search(r"gta ?6|gta ?vi|gta ?vi\b", low)),
            "entities": sorted({e for e in ENTITIES if re.search(rf"\b{re.escape(e)}\b", low)}),
            "event_verbs": sorted({v for v in EVENT_VERBS if re.search(rf"\b{v}\b", low)})}


def _lift(w, W, l, L):
    return round(((w + 1) / (W + 2)) / ((l + 1) / (L + 2)), 2)


def _kind(videos_n, channels_n):
    return "finding" if videos_n >= MIN_VIDEOS and channels_n >= MIN_CHANNELS else "hypothesis"


def _direction(lift):
    return "favours_winners" if lift >= NOTABLE else "favours_losers" if lift <= 1 / NOTABLE else "neutral"


def _rate_table(label_fn, win, lose, top=15):
    """label_fn(video) -> iterable of labels. One row per label: counts, smoothed lift, support, kind, evidence ids."""
    rows = {}
    for group, vs in (("w", win), ("l", lose)):
        for v in vs:
            for lab in {x for x in label_fn(v) if x is not None}:
                r = rows.setdefault(lab, {"label": lab, "w": 0, "l": 0, "channels": set(), "ids": []})
                r[group] += 1
                r["channels"].add(v.get("channel_id"))
                if group == "w" and len(r["ids"]) < 5:
                    r["ids"].append(v["id"])
    out = []
    for r in rows.values():
        n, ch = r["w"] + r["l"], len(r["channels"])
        lift = _lift(r["w"], len(win), r["l"], len(lose))
        out.append({"label": r["label"], "winners": r["w"], "losers": r["l"], "winner_rate": round(r["w"] / max(len(win), 1), 3),
                    "loser_rate": round(r["l"] / max(len(lose), 1), 3), "lift": lift, "direction": _direction(lift),
                    "videos": n, "channels": ch, "kind": _kind(n, ch), "evidence_ids": r["ids"]})
    out.sort(key=lambda x: (x["kind"] != "finding", -x["lift"], -x["videos"]))
    return out[:top]


def matched(res):
    """Winners and losers, keeping only cohorts (age bucket + duration bucket) that contain BOTH, so each is compared with peers."""
    groups = {}
    for r in res.values():
        if r["status"] in ("winner", "loser"):
            groups.setdefault((r["age_bucket"], r["duration_bucket"]), {"winner": [], "loser": []})[r["status"]].append(r["id"])
    win, lose, dropped = [], [], 0
    for g in groups.values():
        if g["winner"] and g["loser"]:
            win += g["winner"]
            lose += g["loser"]
        else:
            dropped += len(g["winner"]) + len(g["loser"])
    return win, lose, dropped


def _tz(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return datetime.timezone(datetime.timedelta(hours=5, minutes=30)) if name == "Asia/Kolkata" else datetime.timezone.utc


def _hour_block(v, tz):
    h = datetime.datetime.fromisoformat(v["published_at"].replace("Z", "+00:00")).astimezone(tz).hour
    return f"{h // 4 * 4:02d}-{h // 4 * 4 + 4:02d}h"


def _med(vals):
    vals = [x for x in vals if x is not None]
    return statistics.median(vals) if vals else None


def confidence(W, L, channels):
    if W >= 30 and L >= 30 and channels >= 10:
        return "high"
    if W >= 10 and L >= 10 and channels >= MIN_CHANNELS:
        return "medium"
    return "low"


def analyze(res, videos, c=None):
    c = c or research.cfg()
    wid, lid, dropped = matched(res)
    vid = lambda i: {**videos[i], "f": title_features(videos[i].get("title"))}
    win, lose = [vid(i) for i in wid], [vid(i) for i in lid]
    tz = _tz(c.get("research_timezone", "Asia/Kolkata"))
    chans = {v.get("channel_id") for v in win + lose}
    feat = lambda k: (lambda v: [v["f"][k]])
    num = lambda k: {"winner_median": _med([v["f"][k] for v in win]), "loser_median": _med([v["f"][k] for v in lose])}
    desc_len = {"winner_median": _med([len(v.get("description") or "") for v in win]),
                "loser_median": _med([len(v.get("description") or "") for v in lose])}
    all_vs = win + lose
    return {
        "sample": {"matched_winners": len(win), "matched_losers": len(lose), "dropped_unmatched": dropped,
                   "channels": len(chans), "scored": sum(1 for r in res.values() if r["status"] != "excluded"),
                   "excluded": sum(1 for r in res.values() if r["status"] == "excluded"),
                   "queries": len({q["q"] for v in all_vs for q in v.get("queries", [])})},
        "confidence": confidence(len(win), len(lose), len(chans)),
        "title": {
            "formulas": _rate_table(feat("formula"), win, lose),
            "curiosity_gap": _rate_table(feat("curiosity_gap"), win, lose),
            "first_words": _rate_table(feat("first_word"), win, lose, top=10),
            "entities": _rate_table(lambda v: v["f"]["entities"], win, lose, top=10),
            "event_verbs": _rate_table(lambda v: v["f"]["event_verbs"], win, lose, top=10),
            "length": num("length"), "caps_ratio": num("caps_ratio"), "exclaim": num("exclaim"),
            "question_rate": {"winners": round(sum(v["f"]["question"] for v in win) / max(len(win), 1), 3),
                              "losers": round(sum(v["f"]["question"] for v in lose) / max(len(lose), 1), 3)},
            "repetition_rate": _repetition([v["title"] for v in all_vs])},
        "hashtags": [dict(r, generic=r["label"] in GENERIC_HASHTAGS,
                          relevant=any(h in r["label"] for h in RELEVANT_HINTS))
                     for r in _rate_table(lambda v: hashtags(v.get("title")) + hashtags(v.get("description")), win, lose, top=25)],
        "hashtag_count": {"winner_median": _med([len(set(hashtags(v.get("title") + " " + (v.get("description") or ""))))
                                                 for v in win]),
                          "loser_median": _med([len(set(hashtags(v.get("title") + " " + (v.get("description") or ""))))
                                                for v in lose])},
        "tags": [r for r in _rate_table(lambda v: [t.lower().strip() for t in v.get("tags", []) if t.strip()], win, lose, top=30)
                 if r["channels"] >= MIN_CHANNELS],         # a tag used by one channel is that channel's branding, not a pattern
        "tag_count": {"winner_median": _med([len(v.get("tags", [])) for v in win]),
                      "loser_median": _med([len(v.get("tags", [])) for v in lose])},
        "description": {"length": desc_len,
                        "has_link": _rate_table(lambda v: ["link"] if re.search(r"https?://", v.get("description") or "") else ["no_link"], win, lose)},
        "duration": _rate_table(lambda v: [res[v["id"]]["duration_bucket"]], win, lose),
        "publish_time": _rate_table(lambda v: [_hour_block(v, tz)], win, lose),
        "notes": ["Winners/losers are compared only within cohorts holding both (same age and duration bucket).",
                  "Duration and timing are correlations (hypotheses unless support is met), not guarantees.",
                  "Evidence is stored as video IDs only; no competitor titles or descriptions are kept."],
    }


def _repetition(titles):
    """Share of titles whose first 4 normalised words match another title's (how formulaic the sample is)."""
    keys = [" ".join(scoring.norm_title(t).split()[:4]) for t in titles if t]
    return round(sum(keys.count(k) > 1 for k in keys) / len(keys), 3) if keys else 0.0


def without_gaming_only(res, videos):
    """The GTA analysis ignores videos that were only ever found by the general-gaming pack (see gaming.py for those)."""
    gaming = {i for i, v in videos.items() if v.get("queries") and all(q.get("pack") == "gaming" for q in v["queries"])}
    return {i: r for i, r in res.items() if i not in gaming}


def run(c=None):
    """Read scores + videos from disk, write data/research/analysis.json atomically."""
    d = research.DIR
    res, videos = cache.read_json(d / "scores.json", {}), cache.read_json(d / "videos.json", {})
    res = without_gaming_only(res, videos)
    out = analyze(res, videos, c)
    out["analyzed_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cache.write_json(d / "analysis.json", out)
    return out


MIN_FOR_LLM = 3


def run_llm(dry_run=False, c=None):
    """One text call that abstracts formulas from the aggregates. Skipped (no call) when there is too little data.
    Uses ai.text_json (provider fallback lives there). Failure keeps the deterministic analysis untouched."""
    from . import prompts
    c = c or research.cfg()
    d = research.DIR
    res, videos = cache.read_json(d / "scores.json", {}), cache.read_json(d / "videos.json", {})
    res = without_gaming_only(res, videos)
    an = cache.read_json(d / "analysis.json")
    if not an:
        return {"skipped": "run `analyze` first"}
    s = an["sample"]
    if s["matched_winners"] < MIN_FOR_LLM or s["matched_losers"] < MIN_FOR_LLM:
        return {"skipped": f"need >= {MIN_FOR_LLM} matched winners and losers (have {s['matched_winners']}/{s['matched_losers']})"}
    smp = prompts.samples(res, videos)
    prompt = prompts.build(an, smp)
    if dry_run:
        return {"dry_run": True, "would_call": 1, "prompt_chars": len(prompt), "approx_tokens": len(prompt) // 4}
    from .. import ai, config
    model = c.get("text_model") or config.load()["ai"]["gemini_text_model"]
    try:
        out = ai.text_json(model, prompt, tag="research", think="low")
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    if not prompts.valid(out):
        return {"error": "model returned JSON without title_formulas"}
    out, removed = prompts.clean(out, smp)
    doc = {"model_version": model, "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "copied_strings_removed": removed, "result": out}
    cache.write_json(d / "llm_analysis.json", doc)
    return {"ok": True, "model": model, "copied_strings_removed": removed}
