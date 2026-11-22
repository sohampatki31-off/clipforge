"""Per-clip metadata writer: ONE text-model call (title candidates, description, hashtags, tags, hook, thumbnail words and the
relevance/safety verdict), then every field goes through metadata_guard. Never invents a fallback title: if the model is
unavailable or keeps producing rejected metadata it raises, and the caller decides (default: hold the clip, retry later)."""
import datetime, random, re
import clipforge.research as research
from .. import config
from . import metadata_guard as guard, patterns, playbook, prompts


class MetadataUnavailable(Exception):
    """The text model could not be reached or is rate-limited on every provider."""


class MetadataRejected(Exception):
    """The model answered, but nothing passed the guardrails after the allowed attempts."""

    def __init__(self, problems):
        super().__init__("; ".join(problems[:4]))
        self.problems = problems


def recent(cid=None, n=100):
    """(titles, formulas) of the last n settled clips, oldest first. Only clips whose metadata was generated or posted count."""
    from .. import store
    rows = [m for m in store.all_clips() if m.get("id") != cid and (m.get("generated") or m.get("status") == "posted")]
    rows.sort(key=lambda m: m.get("uploaded_at") or m.get("created") or "")
    rows = rows[-int(n):]
    return [m["title"] for m in rows], [m.get("title_formula") for m in rows if m.get("title_formula")]


def _source_line(cfg, src):
    if cfg.get("seo", {}).get("credit_source") and src.get("url"):
        return f"Source: {src.get('title', '')} - {src.get('channel', '')}\n{src['url']}"
    return ""


def _verdict(j):
    if not isinstance(j, dict):
        return None
    try:
        score = max(0, min(10, int(float(j.get("viral_score", 0)))))
    except (TypeError, ValueError):
        score = 0
    return {"relevant": j.get("relevant") is not False, "viral_score": score, "safe": j.get("safe") is not False,
            "reason": str(j.get("reason", ""))[:120]}


def _thumb_words(s):
    ws = [w for w in re.findall(r"[A-Za-z0-9']+", str(s or "")) if w.lower() not in guard.PROFANITY]
    ws = [w for w in ws if w.lower() not in guard.CLAIM_WORDS][:3]
    return " ".join(ws) or "GTA 6"


KEYS = ("selected_title", "title_candidates", "title", "description")


def coerce(raw):
    """Free models sometimes wrap the answer: [{...}], {"result": {...}}, {"answer": {...}}, a JSON string holding the object, or a
    list of title strings. Unwrap what can safely be unwrapped; anything else is returned unchanged for the guardrail to reject."""
    import json as _json
    for _ in range(4):
        if isinstance(raw, str):
            try:
                raw = _json.loads(raw)
            except ValueError:
                return raw
        if isinstance(raw, list):
            objs = [x for x in raw if isinstance(x, dict)]
            if objs:
                raw = objs[0]
            elif raw and all(isinstance(x, str) for x in raw):          # ["title one", "title two", ...]: titles only
                return {"title_candidates": raw[:3], "selected_title": raw[0]}
            else:
                return raw
        if isinstance(raw, dict) and not any(k in raw for k in KEYS):
            nested = [v for v in raw.values() if isinstance(v, (dict, list)) and v]
            if len(nested) == 1:                                           # one wrapper key around the real answer: go inside
                raw = nested[0]
                continue
        return raw
    return raw


_PUNCT = {"‑": "-", "‐": "-", "‒": "-", "–": "-", "—": " - ", "‘": "'", "’": "'", "“": '"', "”": '"', " ": " "}


def plain(x):
    """The free models like non-breaking hyphens and curly quotes, which look odd in a YouTube title: use plain characters."""
    if isinstance(x, str):
        for a, b in _PUNCT.items():
            x = x.replace(a, b)
        return re.sub(r"[ 	]{2,}", " ", x)          # only runs of spaces: line breaks must survive
    if isinstance(x, list):
        return [plain(i) for i in x]
    if isinstance(x, dict):
        return {k: plain(v) for k, v in x.items()}
    return x


def assemble(raw, ctx, pb, limits, titles, formulas, cfg, pick_cta=""):
    """Validate one model answer. Returns (meta | None, problems). Pure: no network, no disk."""
    raw = plain(coerce(raw))
    if not isinstance(raw, dict):
        return None, [f"answer was not a JSON object (got {type(raw).__name__}: {str(raw)[:80]!r}): reply with one JSON object only"]
    cands = [str(x).strip() for x in ([raw.get("selected_title")] + list(raw.get("title_candidates") or [])) if x]
    cands = list(dict.fromkeys(c for c in cands if c))
    if not cands:
        return None, ["no title provided"]
    title, formula, notes = None, None, []
    for t in cands:
        f = patterns.formula_of(t)
        pr = guard.check_title(t, ctx, titles, formulas, f, limits)
        if not pr:
            title, formula = t, f
            break
        notes.append(f"'{t[:40]}': {pr[0]}")
    if title is None:
        return None, notes[:4]
    prose = re.sub(r"\s+", " ", str(raw.get("description") or "")).strip()
    hashtags = guard.fix_hashtags(raw.get("hashtags") or [], title, ctx, limits, pb.get("hashtag_candidates", []))
    tags = guard.fix_tags(raw.get("tags") or [], title, ctx, limits, (), pb.get("tag_candidates", []))
    problems = guard.check_all({"title": title, "prose": prose, "hashtags": hashtags, "tags": tags}, ctx, titles, formulas,
                               formula, limits, (), pb.get("tag_candidates", []))
    if problems:
        return None, [f"{k}: {x}" for k, v in problems.items() for x in v]
    parts = [prose, _source_line(cfg, ctx.get("source") or {}), pick_cta, " ".join(hashtags)]
    desc = "\n\n".join(x for x in [parts[0], "\n".join(x for x in parts[1:3] if x), parts[3]] if x)
    hook = raw.get("hook_type") if raw.get("hook_type") in prompts.HOOK_TYPES else None
    conf = raw.get("metadata_confidence") if raw.get("metadata_confidence") in playbook.CONFIDENCE else "medium"
    sim, _ = guard.most_similar(title, titles[-int(limits["recent_titles"]):])
    return {"title": title, "description": desc, "tags": tags, "hashtags": hashtags,
            "thumb_text": _thumb_words(raw.get("thumb_text")), "title_formula": formula, "hook_type": hook,
            "metadata_confidence": conf, "judge": _verdict(raw.get("judge")),
            "title_candidates": cands[:3],
            "policy_checks": {"title": True, "description": True, "hashtags": True, "tags": True,
                              "max_similarity_to_recent": round(sim, 2)}}, []


def write(ctx, cfg=None, cid=None, rng=None, recents=None):
    """ctx: transcript, duration, source{title,channel,url}, optional label. Returns a metadata dict (see assemble)."""
    from .. import ai
    cfg = cfg or config.load()
    c = research.cfg()
    pb, src = playbook.load()
    limits = {**playbook.LIMITS, **pb.get("limits", {})}
    titles, formulas = recents if recents is not None else recent(cid, limits["recent_titles"])
    explore = (rng or random).random() < float(limits["exploration_share"])
    model = c.get("text_model") or cfg["ai"]["gemini_text_model"]
    problems = None
    for attempt in range(max(1, int(c.get("metadata_max_attempts", 2)))):
        prompt = prompts.metadata_prompt(ctx, pb, titles, explore, cfg.get("seo", {}).get("brand_voice", ""), problems)
        try:
            raw = ai.text_json(model, prompt, tag="seo", think="minimal")
        except Exception as e:
            raise MetadataUnavailable(f"{type(e).__name__}: {str(e)[:150]}") from e
        meta, problems = assemble(raw, ctx, pb, limits, titles, formulas, cfg, c.get("cta", ""))
        if meta:
            meta.update(playbook_version=playbook.version(pb), playbook_source=src, exploration=explore,
                        metadata_source=f"ai:{model}", metadata_attempts=attempt + 1,
                        metadata_at=datetime.datetime.now().isoformat(timespec="seconds"))
            return meta
    raise MetadataRejected(problems or ["rejected"])
