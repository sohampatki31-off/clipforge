"""Human-readable report (data/research/latest_report.md) from analysis.json (+ llm_analysis.json when present)."""
import os
from pathlib import Path
import clipforge.research as research
from .. import config
from . import cache, quota


def report_path(c=None):
    p = Path((c or research.cfg())["report_path"])
    return p if p.is_absolute() else config.ROOT / p


def _table(rows, cols, limit=10):
    if not rows:
        return "_no data_\n"
    out = ["| " + " | ".join(h for h, _ in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows[:limit]:
        out.append("| " + " | ".join(str(r.get(k, "")) for _, k in cols) + " |")
    return "\n".join(out) + "\n"


FORM = [("pattern", "label"), ("win", "winners"), ("lose", "losers"), ("lift", "lift"), ("videos", "videos"),
        ("channels", "channels"), ("kind", "kind"), ("direction", "direction")]


def render(an, llm=None, led=None, browser=None):
    s, t = an["sample"], an["title"]
    L = ["# GTA 6 Shorts metadata research", "",
         f"Analysed {an.get('analyzed_at', '?')}. Confidence: **{an['confidence']}**.", "",
         f"- Matched winners: {s['matched_winners']}, losers: {s['matched_losers']} "
         f"(unmatched dropped: {s['dropped_unmatched']}), channels: {s['channels']}, queries: {s['queries']}",
         f"- Scored videos: {s['scored']}, excluded: {s['excluded']}"]
    if led:
        L.append(f"- Research quota today: {led['searches']} searches, {led['units']} units (Pacific day {quota.pacific_day()})")
    L += ["", "> Correlations from public data, not causes. Rows marked `hypothesis` have fewer than 5 videos or 3 channels.", "",
          "## Title formulas", _table(t["formulas"], FORM),
          "## Curiosity gap", _table(t["curiosity_gap"], FORM),
          "## Events and entities", _table(t["event_verbs"] + t["entities"], FORM),
          f"## Title shape\n\n- Length (median): winners {t['length']['winner_median']}, losers {t['length']['loser_median']}\n"
          f"- ALL-CAPS ratio (median): winners {t['caps_ratio']['winner_median']}, losers {t['caps_ratio']['loser_median']}\n"
          f"- Question rate: winners {t['question_rate']['winners']}, losers {t['question_rate']['losers']}\n"
          f"- Repetition across the sample: {t['repetition_rate']}\n",
          "## Hashtags", _table(an["hashtags"], FORM + [("generic", "generic"), ("relevant", "relevant")], 15),
          f"Median hashtags per video: winners {an['hashtag_count']['winner_median']}, losers {an['hashtag_count']['loser_median']}. "
          "New clips get 3-5.\n",
          "## Tags (used by 3+ channels)", _table(an["tags"], FORM, 15),
          "## Duration (hypothesis)", _table(an["duration"], FORM),
          "## Publish time, research timezone (hypothesis)", _table(an["publish_time"], FORM)]
    if llm and llm.get("result"):
        r = llm["result"]
        L += ["## Model analysis", f"_Model: {llm['model_version']}. Strings copying competitor titles removed: "
              f"{llm['copied_strings_removed']}._", "", "**Winner vs loser**", *[f"- {x}" for x in r.get("winner_vs_loser", [])],
              "", "**Title formulas**"]
        L += [f"- {f.get('formula')} ({f.get('kind')}, {f.get('confidence')}): {f.get('why', '')}" for f in r.get("title_formulas", [])]
        L += ["", "**Avoid**", *[f"- {x}" for x in r.get("avoid", [])], ""]
    if browser:
        L += ["## Manual browser sample (hypothesis)", f"_{browser['completed']} of {browser['sampled']} sampled videos reviewed by hand. {browser['note']}_", ""]
        for k in ("cover_treatment", "first_visual", "series_label"):
            L.append(f"- {k}: winners {browser[k]['winner']['counts']} (n={browser[k]['winner']['n']}), "
                     f"losers {browser[k]['loser']['counts']} (n={browser[k]['loser']['n']})")
        L.append("")
    L += ["## Notes", *[f"- {n}" for n in an["notes"]], ""]
    return "\n".join(L)


def write(c=None):
    d = research.DIR
    an = cache.read_json(d / "analysis.json")
    if not an:
        return None
    text = render(an, cache.read_json(d / "llm_analysis.json"), quota.Ledger().today(),
                  cache.read_json(d / "browser_summary.json"))
    p = report_path(c)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)
    return p
