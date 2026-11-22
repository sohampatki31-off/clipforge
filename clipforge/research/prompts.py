"""Prompt for the optional LLM analysis step, and cleaning of its output.
The model sees aggregate statistics plus a few transient title samples so it can abstract formulas; samples are never
stored, and any output string that copies a sample title is dropped before it can reach the playbook."""
import json
from . import scoring

ANALYST = """You are the research analyst for a GTA 6 Shorts metadata system. You receive comparable public YouTube metadata, statistics snapshots, channel size, age, duration, language, and breakout metrics.

Find repeatable patterns, not copied wording. Compare winners only with losers from the same cohort. Raw views are insufficient. Prefer patterns found in at least 3 channels and 5 videos. Mark weak findings as hypotheses. Separate correlation from causation. Do not recommend unrelated keywords, hashtag stuffing, misleading curiosity gaps, or exact copied titles.

Return JSON containing winner-vs-loser differences, abstract title formulas, hook categories, 3-5 hashtag rules, 5-10 precise tag rules, description structure, duration/posting-time hypotheses, metadata patterns to avoid, and evidence video IDs with confidence."""

SCHEMA = {
    "winner_vs_loser": ["string"],
    "title_formulas": [{"formula": "abstract template with [slots], no real titles", "why": "string", "kind": "finding|hypothesis",
                        "confidence": "low|medium|high", "evidence_ids": ["video id"]}],
    "hook_categories": [{"type": "question|surprise|threat|challenge|reaction|reveal|punchline", "note": "string",
                         "kind": "finding|hypothesis"}],
    "hashtag_rules": [{"rule": "string", "kind": "finding|hypothesis", "evidence_ids": ["video id"]}],
    "tag_rules": [{"rule": "string", "kind": "finding|hypothesis"}],
    "description_structure": "string",
    "duration_hypotheses": ["string"], "posting_time_hypotheses": ["string"],
    "avoid": ["string"],
}


def samples(res, videos, n=20):
    """Up to n winner and n loser titles (highest/lowest breakout score) - transient prompt context only."""
    by = lambda st: sorted((r for r in res.values() if r["status"] == st), key=lambda r: r["breakout_score"],
                           reverse=(st == "winner"))[:n]
    pick = lambda rs: [{"id": r["id"], "title": videos[r["id"]]["title"], "score": round(r["breakout_score"]),
                        "age_bucket": r["age_bucket"], "duration_bucket": r["duration_bucket"]} for r in rs]
    return {"winners": pick(by("winner")), "losers": pick(by("loser"))}


def build(analysis, smp):
    slim = {k: analysis[k] for k in ("sample", "confidence", "title", "hashtags", "tags", "description", "duration", "publish_time")}
    return (f"{ANALYST}\n\nOutput JSON shape:\n{json.dumps(SCHEMA)}\n\nAggregate statistics (matched winners vs losers):\n"
            f"{json.dumps(slim, ensure_ascii=False)}\n\nTitle samples for abstraction only. Never repeat them:\n"
            f"{json.dumps(smp, ensure_ascii=False)}")


def _walk(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _copies(text, titles):
    n = scoring.norm_title(text)
    return bool(n) and any(t and (n == t or (len(t) >= 15 and t in n)) for t in titles)


def clean(out, smp):
    """Drop any string that reproduces a sample title. Returns (cleaned, removed_count). Structure is preserved."""
    titles = {scoring.norm_title(x["title"]) for g in smp.values() for x in g}
    removed = [0]

    def go(o):
        if isinstance(o, str):
            if _copies(o, titles):
                removed[0] += 1
                return None
            return o
        if isinstance(o, dict):
            return {k: go(v) for k, v in o.items()}
        if isinstance(o, list):
            return [x for x in (go(v) for v in o) if x is not None]
        return o
    return go(out), removed[0]


def valid(out):
    return isinstance(out, dict) and isinstance(out.get("title_formulas"), list)


# ---- per-clip metadata prompt (Phase 5) ------------------------------------------------------------------------------
HOOK_TYPES = ("question", "surprise", "threat", "challenge", "reaction", "reveal", "punchline")

CLIP_WRITER = """You write metadata for one original GTA 6 gaming Short.

Write only metadata supported by the actual clip. Do not invent events, characters, quotes, missions, outcomes, leaks, confirmations, or emotions.

Title rules: prefer 35-70 characters; put the concrete event early. Make the title TEMPTING but TRUE: tease the single most surprising, funny or high-stakes thing that really happens in the clip, and where the clip has an outcome, hold it back (a curiosity gap such as "...and then the helicopter showed up"). Use one specific detail from the clip (a number, a vehicle, a place, what went wrong, who did what) instead of vague hype words like "insane", "crazy" or "epic". First-person or "When..." framing is welcome. Never promise anything the clip does not show: a title that does not match the clip makes viewers swipe away and counts as deceptive metadata. Provide three candidates in clearly different formulas and select the most clickable one that is still accurate. Reject generic titles such as "GTA 6: Insane Moment"; do not start the title with "GTA 6:" every time (vary the opening, and mention GTA 6 naturally or leave it to the tags when the clip is obviously GTA); no ALL CAPS, repeated punctuation, or unsupported "leaked/confirmed/viral" claims; do not repeat or closely resemble any recent title below; do not reuse one formula more than three uploads in a row. Titles must be at least 25 characters and name the actual moment (never fragments like "one of them"). Never end a title with "what happened next?", "you won't believe" or "wait for it", and do not end it the way the recent titles end: vary the shape between a plain statement, a quote, a question, a "When..." line, a number-led line and a "He/She/I... then..." line.
Description rules: 1-2 natural sentences. The first sentence is a specific hook about a real moment in the clip (not a restatement of the title); no transcript dump, no hashtags inside the sentences, one truthful call to action at most, no unrelated keywords. Every description must be different from the others.
Hashtag rules: exactly 3-5 relevant hashtags, include #GTA6 only when accurate, never unrelated trending hashtags.
Tag rules: 5-10 precise tags (game, mode, event, character, spelling variants); never random spoken words; never put tags in the description."""


def metadata_prompt(ctx, pb, recent_titles, explore=False, brand_voice="", problems=None):
    src = ctx.get("source") or {}
    formulas = [f"- {r['text']} ({r['kind']}, {r['confidence']})" for r in pb.get("title_formulas", [])[:6]]
    L = pb.get("limits", {})
    parts = [CLIP_WRITER, "",
             f"Clip transcript (may be noisy speech): {(ctx.get('transcript') or '(no speech)')[:1500]}",
             f"Source video: {src.get('title', '')} by {src.get('channel', '')}",
             f"Clip length: {round(ctx.get('duration', 0))}s" + (f"; event summary: {ctx['label']}" if ctx.get("label") else ""),
             "", f"Playbook {pb.get('playbook_version')} (patterns to ABSTRACT, never copy; hypotheses are weak evidence):",
             *formulas, f"Candidate hashtags: {', '.join(pb.get('hashtag_candidates', []))}",
             f"Candidate tags: {', '.join(pb.get('tag_candidates', []))}",
             "Avoid: " + "; ".join(pb.get("metadata_bans", [])[:12])]
    if ctx.get("note"):
        parts += ["", "OWNER'S NOTE - the channel owner watched this clip and understands its language (English, Hindi, Marathi). "
                  "This is the truth about what happens and what the streamer means; it beats the transcript. Build the title, "
                  "description and thumb_text on it, and follow any style request in it (still within the rules above). Use ONLY what the note "
                  "says happens: do not invent an event, outcome, reaction, number or detail that the note does not state, and do not promise "
                  "in the title something the clip does not show. A curious or teasing title is fine; a made-up fact is not:",
                  str(ctx["note"])[:800]]
    if explore:
        parts.append("EXPLORATION RUN: prefer a title formula from the list that is not the first one, and say which you used.")
    if brand_voice:
        parts.append(f"Brand voice: {brand_voice}")
    recent_lines = [f"- {t}" for t in recent_titles[-15:]] or ["- (none)"]
    parts += ["", "Recent titles (do not repeat or resemble):", *recent_lines]
    if problems:
        parts += ["", "Your previous answer was rejected for these reasons. Fix them:", *[f"- {x}" for x in problems[:8]]]
    parts += ["", "Return ONLY JSON: " + str({
        "title_candidates": ["3 distinct titles"], "selected_title": "one of them", "title_formula": "short name of the pattern used",
        "description": "1-2 sentences, no hashtags", "hashtags": [f"{L.get('hashtags_min', 3)}-{L.get('hashtags_max', 5)} items with #"],
        "tags": [f"{L.get('tags_min', 5)}-{L.get('tags_max', 10)} items, no #"], "hook_type": "|".join(HOOK_TYPES),
        "thumb_text": "2-3 punchy words, no claims", "metadata_confidence": "low|medium|high",
        "judge": {"relevant": "bool: clip is about GTA 6 gameplay/trailers/news", "viral_score": "0-10",
                  "safe": "bool: no slurs, hate, graphic content, doxxing", "reason": "<=15 words"}})]
    return "\n".join(parts)
