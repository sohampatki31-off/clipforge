"""Versioned metadata playbook: built from analysis.json (+ llm_analysis.json), validated, swapped in atomically, previous two
versions kept. A missing or invalid playbook never breaks metadata generation: load() falls back to DEFAULT_PLAYBOOK."""
import datetime, json, os, shutil
from pathlib import Path
import clipforge.research as research
from .. import config
from . import cache

KINDS = ("finding", "hypothesis")
CONFIDENCE = ("low", "medium", "high")
KEEP_HISTORY = 2
MAX_EVIDENCE_IDS = 100

FORMULA_TEXT = {
    "belief_reversal": "He thought [belief]... then [reversal]",
    "did_not_expect": "The [character/player] did NOT expect this",
    "one_mistake_payoff": "One mistake turned into [payoff]",
    "changes_everything": "This [mechanic/location] changes everything",
    "reaction_when": "[Reaction] when [specific GTA event] happened",
    "event_then_consequence": "[Specific event]... then [unexpected consequence]",
    "challenge_question": "Can [who] [hard thing] in GTA 6?",
    "question": "[Question about the specific event]?",
    "hidden_secret": "[Hidden detail] most players miss",
    "ranking_list": "[N] [things] in GTA 6",
    "pov_be_like": "POV: [situation]",
}
DEFAULT_BANS = ["generic titles such as 'GTA 6: Insane Moment'", "unsupported 'leaked', 'confirmed' or 'viral' claims",
                "ALL CAPS titles or repeated punctuation", "raw transcript text in descriptions",
                "random spoken words as tags", "hashtags unrelated to the clip", "titles that copy another creator's title",
                "promising events that are not in the clip"]
LIMITS = {"title_min": 35, "title_max": 70, "hashtags_min": 3, "hashtags_max": 5, "tags_min": 5, "tags_max": 10,
          "similarity_threshold": 0.82, "formula_max_streak": 3, "recent_titles": 100, "exploration_share": 0.2}
DESCRIPTION_TEMPLATE = ("{sentence_1} {sentence_2_optional}\n{source_line_optional}\n{one_truthful_cta_optional}\n\n"
                        "{hashtags_3_to_5}")


class PlaybookInvalid(Exception):
    pass


def _rule(id_, text, kind="hypothesis", confidence="low", videos=0, channels=0, evidence=None, **extra):
    return {"id": id_, "text": text, "kind": kind, "confidence": confidence,
            "support": {"videos": videos, "channels": channels}, "evidence_ids": list(evidence or []), **extra}


DEFAULT_PLAYBOOK = {
    "schema_version": 1, "playbook_version": "builtin", "scope": "gta6_shorts",
    "sample": {"query_count": 0, "video_count": 0, "winner_count": 0, "loser_count": 0}, "confidence": "low",
    "title_formulas": [_rule(f"title.{k}", FORMULA_TEXT[k]) for k in
                       ("event_then_consequence", "reaction_when", "belief_reversal", "challenge_question")],
    "hook_patterns": [_rule("hook.reaction", "reaction"), _rule("hook.surprise", "surprise"), _rule("hook.reveal", "reveal")],
    "hashtag_rules": [_rule("hashtag.count", "Exactly 3-5 relevant hashtags; #GTA6 only when the clip is GTA 6."),
                      _rule("hashtag.generic", "Avoid generic or unrelated hashtags such as #fyp or #viral.")],
    "hashtag_candidates": ["#GTA6", "#GTA6Gameplay", "#GamingShorts", "#GTAVI"],
    "tag_rules": [_rule("tag.count", "5-10 precise tags: game, mode or mechanic, event, character, spelling variants.")],
    "tag_candidates": ["gta 6", "gta vi", "gta 6 gameplay", "gta 6 clips", "gaming shorts"],
    "description_template": DESCRIPTION_TEMPLATE,
    "duration_guidance": [], "publish_time_hypotheses": [], "metadata_bans": DEFAULT_BANS,
    "limits": LIMITS, "source_video_ids": [], "evidence": [], "model_version": "",
}


# ---- paths -----------------------------------------------------------------------------------------------------------
def path(c=None):
    p = Path((c or research.cfg())["playbook_path"])
    return p if p.is_absolute() else config.ROOT / p


def history_dir(c=None):
    return path(c).parent / "history"


# ---- validation ------------------------------------------------------------------------------------------------------
def validate(pb):
    """Returns a list of problems (empty = valid)."""
    e = []
    if not isinstance(pb, dict):
        return ["playbook is not an object"]
    for k, t in (("schema_version", int), ("playbook_version", str), ("scope", str), ("sample", dict), ("confidence", str),
                 ("title_formulas", list), ("hook_patterns", list), ("hashtag_rules", list), ("hashtag_candidates", list),
                 ("tag_rules", list), ("tag_candidates", list), ("description_template", str), ("duration_guidance", list),
                 ("publish_time_hypotheses", list), ("metadata_bans", list), ("limits", dict), ("source_video_ids", list),
                 ("evidence", list), ("model_version", str)):
        if not isinstance(pb.get(k), t):
            e.append(f"{k}: missing or not {t.__name__}")
    if e:
        return e
    if pb["schema_version"] != 1:
        e.append("schema_version must be 1")
    if pb["confidence"] not in CONFIDENCE:
        e.append("confidence must be low, medium or high")
    if pb["playbook_version"] != "builtin":
        try:
            datetime.datetime.fromisoformat(pb["playbook_version"].replace("Z", "+00:00"))
        except ValueError:
            e.append("playbook_version is not an ISO timestamp")
    for k in ("query_count", "video_count", "winner_count", "loser_count"):
        if not isinstance(pb["sample"].get(k), int) or pb["sample"][k] < 0:
            e.append(f"sample.{k} must be a non-negative integer")
    for k in ("title_formulas", "hook_patterns", "hashtag_rules", "tag_rules", "duration_guidance", "publish_time_hypotheses"):
        for r in pb[k]:
            if not isinstance(r, dict) or not isinstance(r.get("text"), str) or not r["text"].strip():
                e.append(f"{k}: every rule needs non-empty text")
            elif r.get("kind") not in KINDS:
                e.append(f"{k}: rule '{r['text'][:30]}' needs kind finding|hypothesis")
    for r in pb["publish_time_hypotheses"] + pb["duration_guidance"]:
        if isinstance(r, dict) and r.get("kind") == "finding":
            e.append("timing and duration are correlations: they must stay hypotheses")
    for k, lo, hi in (("hashtag_candidates", 1, 12), ("tag_candidates", 1, 30)):
        v = pb[k]
        if not lo <= len(v) <= hi:
            e.append(f"{k}: expected {lo}-{hi} items, got {len(v)}")
        if len({x.lower() for x in v if isinstance(x, str)}) != len(v):
            e.append(f"{k}: duplicates")
    for h in pb["hashtag_candidates"]:
        if not (isinstance(h, str) and h.startswith("#") and " " not in h and len(h) > 1):
            e.append(f"hashtag candidate '{h}' must look like #Tag")
    if not pb["metadata_bans"] or not all(isinstance(x, str) and x for x in pb["metadata_bans"]):
        e.append("metadata_bans must be a non-empty list of strings")
    if not pb["description_template"].strip():
        e.append("description_template is empty")
    L = pb["limits"]
    try:
        if not (1 <= L["hashtags_min"] <= L["hashtags_max"] <= 5 and 3 <= L["hashtags_min"]):
            e.append("limits: hashtags must be 3-5")
        if not (5 <= L["tags_min"] <= L["tags_max"] <= 10):
            e.append("limits: tags must be 5-10")
        if not (0.5 <= L["similarity_threshold"] <= 1):
            e.append("limits: similarity_threshold must be 0.5-1")
        if not (0 <= L["exploration_share"] <= 0.5):
            e.append("limits: exploration_share must be 0-0.5")
        if not (1 <= L["title_min"] <= L["title_max"] <= 100):
            e.append("limits: bad title length range")
    except (KeyError, TypeError):
        e.append("limits: missing or non-numeric values")
    if not all(isinstance(x, str) for x in pb["source_video_ids"]):
        e.append("source_video_ids must be strings")
    return e


# ---- build -----------------------------------------------------------------------------------------------------------
def _conf(kind, overall):
    return "low" if kind == "hypothesis" or overall == "low" else overall


def _row_rule(prefix, row, text, overall, **extra):
    return _rule(f"{prefix}.{row['label']}", text, row["kind"], _conf(row["kind"], overall), row["videos"], row["channels"],
                 row["evidence_ids"], lift=row["lift"], **extra)


def build(analysis, llm=None, now=None):
    """Turn analysis rows into a playbook dict. Pure function; does not write."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    s, overall = analysis["sample"], analysis["confidence"]
    pb = json.loads(json.dumps(DEFAULT_PLAYBOOK))
    pb["playbook_version"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    pb["sample"] = {"query_count": s["queries"], "video_count": s["scored"], "winner_count": s["matched_winners"],
                    "loser_count": s["matched_losers"]}
    pb["confidence"] = overall
    t = analysis["title"]
    good = [r for r in t["formulas"] if r["direction"] == "favours_winners" and r["label"] in FORMULA_TEXT]
    if good:
        pb["title_formulas"] = [_row_rule("title", r, FORMULA_TEXT[r["label"]], overall) for r in good[:6]]
    bad = [r for r in t["formulas"] if r["direction"] == "favours_losers" and r["kind"] == "finding"]
    pb["metadata_bans"] = DEFAULT_BANS + [f"title formula '{r['label']}' (underperforms in matched data)" for r in bad]
    gaps = [r for r in t["curiosity_gap"] if r["direction"] == "favours_winners" and r["label"] != "none"]
    if gaps:
        pb["hook_patterns"] = [_row_rule("hook", r, f"{r['label']} curiosity gap in the title", overall) for r in gaps]
    # GTA-tied tags, or topical non-generic tags that favour winners (the writer still checks each against the actual clip)
    cand = [r for r in analysis["hashtags"] if not r["generic"] and r["direction"] != "favours_losers"
            and (r["relevant"] or r["direction"] == "favours_winners")]
    if cand:
        pb["hashtag_candidates"] = _dedupe(["#GTA6"] + [_cased(r["label"]) for r in cand])[:10]
        pb["hashtag_rules"] += [_row_rule("hashtag", r, f"{_cased(r['label'])} appears more among winners", overall) for r in cand[:5]]
    pb["metadata_bans"] += [f"hashtag {r['label']} (generic and not tied to winners)" for r in analysis["hashtags"]
                            if r["generic"] and r["direction"] == "favours_losers" and r["kind"] == "finding"]
    tags = [r for r in analysis["tags"] if r["direction"] != "favours_losers"]
    if tags:
        pb["tag_candidates"] = _dedupe(pb["tag_candidates"][:2] + [r["label"] for r in tags])[:20]
    pb["duration_guidance"] = [dict(_row_rule("duration", r, f"{r['label']} videos win more often (hypothesis)", overall), kind="hypothesis")
                               for r in analysis["duration"] if r["direction"] == "favours_winners"]
    pb["publish_time_hypotheses"] = [dict(_row_rule("time", r, f"Publishing in the {r['label']} block (research timezone) is associated "
                                                   "with winners (hypothesis)", overall), kind="hypothesis")
                                     for r in analysis["publish_time"] if r["direction"] == "favours_winners"]
    if llm and llm.get("result"):
        r = llm["result"]
        pb["model_version"] = llm.get("model_version", "")
        for f in r.get("title_formulas", []):
            if isinstance(f, dict) and isinstance(f.get("formula"), str) and f["formula"].strip():
                # a model's own "finding"/"high confidence" is never trusted: only our counted support (>=5 videos, >=3 channels)
                # can make a finding, and the model abstracts formulas, it does not count them
                pb["title_formulas"].append(_rule(f"title.model.{len(pb['title_formulas'])}", f["formula"].strip(), "hypothesis", "low",
                                                  evidence=[x for x in f.get("evidence_ids", []) if isinstance(x, str)][:5],
                                                  source="model"))
        pb["metadata_bans"] += [x for x in r.get("avoid", []) if isinstance(x, str) and x.strip()]
        if isinstance(r.get("description_structure"), str) and r["description_structure"].strip():
            pb["description_note"] = r["description_structure"].strip()[:300]
    pb["metadata_bans"] = _dedupe(pb["metadata_bans"])
    ids = []
    for k in ("title_formulas", "hook_patterns", "hashtag_rules", "duration_guidance", "publish_time_hypotheses"):
        for r in pb[k]:
            ids += r.get("evidence_ids", [])
    pb["source_video_ids"] = _dedupe(ids)[:MAX_EVIDENCE_IDS]
    pb["evidence"] = [{"rule": r["id"], "video_ids": r["evidence_ids"], "support": r["support"]}
                      for k in ("title_formulas", "hook_patterns", "hashtag_rules") for r in pb[k] if r.get("evidence_ids")]
    pb["analysis_at"] = analysis.get("analyzed_at")
    return pb


def _cased(tag):
    known = {"#gta6": "#GTA6", "#gtavi": "#GTAVI", "#gta6gameplay": "#GTA6Gameplay", "#gamingshorts": "#GamingShorts"}
    return known.get(tag, tag)


def _dedupe(xs):
    seen, out = set(), []
    for x in xs:
        if x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out


# ---- write / load ----------------------------------------------------------------------------------------------------
def write(pb, c=None):
    """Validate, write to a temp file, re-read and re-validate it, archive the current file, then swap. Raises PlaybookInvalid
    (and leaves the current playbook untouched) on any problem."""
    errs = validate(pb)
    if errs:
        raise PlaybookInvalid("; ".join(errs[:5]))
    p = path(c)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(pb, indent=1, ensure_ascii=False), encoding="utf-8")
    try:
        errs = validate(json.loads(tmp.read_text(encoding="utf-8")))
        if errs:
            raise PlaybookInvalid("written file failed validation: " + "; ".join(errs[:3]))
        with cache.locked(p):
            if p.exists():
                h = history_dir(c)
                h.mkdir(parents=True, exist_ok=True)
                old = cache.read_json(p, {})
                stamp = str(old.get("playbook_version", "unknown")).replace(":", "-")
                shutil.copy2(p, h / f"{p.stem}.{stamp}.json")
                for f in sorted(h.glob(f"{p.stem}.*.json"))[:-KEEP_HISTORY]:
                    f.unlink()
            os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return p


def load(c=None):
    """Returns (playbook, source). source is 'file' or 'builtin:<reason>'. Never raises."""
    p = path(c)
    if not p.exists():
        return json.loads(json.dumps(DEFAULT_PLAYBOOK)), "builtin:missing"
    try:
        pb = json.loads(p.read_text(encoding="utf-8"))
    except Exception as ex:
        return json.loads(json.dumps(DEFAULT_PLAYBOOK)), f"builtin:unreadable ({type(ex).__name__})"
    errs = validate(pb)
    if errs:
        return json.loads(json.dumps(DEFAULT_PLAYBOOK)), f"builtin:invalid ({errs[0]})"
    return pb, "file"


def version(pb):
    return pb.get("playbook_version", "builtin")


def build_from_disk(dry_run=False, force=False, c=None):
    d = research.DIR
    an = cache.read_json(d / "analysis.json")
    if not an:
        return {"error": "no analysis: run `analyze` first"}
    s = an["sample"]
    if s["matched_winners"] + s["matched_losers"] == 0 and not force:
        return {"error": "analysis has no matched winners/losers; refusing to replace the playbook with defaults (use --force)"}
    pb = build(an, cache.read_json(d / "llm_analysis.json"))
    out = {"playbook_version": pb["playbook_version"], "confidence": pb["confidence"], "sample": pb["sample"],
           "title_formulas": len(pb["title_formulas"]), "hashtag_candidates": pb["hashtag_candidates"],
           "tag_candidates": len(pb["tag_candidates"]), "problems": validate(pb), "dry_run": dry_run}
    if dry_run or out["problems"]:
        return out
    out["written"] = str(write(pb, c))
    return out
