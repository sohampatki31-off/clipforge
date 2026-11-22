"""Low-volume qualitative research that the API cannot show (cover treatment, recurring series labels, first visual, a short note
on a public transcript). This module NEVER fetches a page: it picks a small sample of scored videos, writes a sheet with their
links, and aggregates the notes a person types in after looking at them. Competitor titles and descriptions are never stored."""
import re
import clipforge.research as research
from . import cache

COVER = ("face_closeup", "gameplay_frame", "text_overlay", "split_screen", "logo_only", "other")
FIRST_VISUAL = ("action", "reaction_face", "menu_map", "text_card", "other")
MAX_SAMPLE = 20
NOTE_LEN = 200
URL = re.compile(r"https?://\S+")


def _paths():
    d = research.DIR
    return d / "browser_sample.json", d / "browser_notes.json", d / "browser_summary.json", d / "browser_sample.md"


def pick(scores, taken=(), n=10):
    """Half top winners, half lowest-scoring losers (matched comparison), skipping videos already sampled. Capped at MAX_SAMPLE."""
    n = max(2, min(int(n), MAX_SAMPLE))
    rows = [r for r in scores.values() if r["status"] in ("winner", "loser") and r["id"] not in set(taken)]
    win = sorted((r for r in rows if r["status"] == "winner"), key=lambda r: -r["breakout_score"])
    lose = sorted((r for r in rows if r["status"] == "loser"), key=lambda r: r["breakout_score"])
    k = n // 2
    chosen = win[:k] + lose[:n - k]
    rest = win[k:] + lose[n - k:]                     # one side ran short: top up from the other
    return chosen + rest[:n - len(chosen)]


def blank(r):
    return {"video_id": r["id"], "url": f"https://www.youtube.com/shorts/{r['id']}", "status": r["status"],
            "score": round(r["breakout_score"]), "cover_treatment": None, "series_label": None, "first_visual": None,
            "transcript_note": "", "done": False}


def make_sample(n=None, c=None):
    c = c or research.cfg()
    n = n or int(c.get("browser_sample_size", 10))
    sample_p, notes_p, _, md_p = _paths()
    scores = cache.read_json(research.DIR / "scores.json", {})
    old = cache.read_json(notes_p, {"entries": []})
    taken = [e["video_id"] for e in old["entries"]]
    new = [blank(r) for r in pick(scores, taken, n)]
    if not new:
        return {"error": "no scored winners/losers left to sample (run score first, or everything is already sampled)"}
    entries = old["entries"] + new
    cache.write_json(notes_p, {"instructions": INSTRUCTIONS, "entries": entries})
    cache.write_json(sample_p, {"new": [e["video_id"] for e in new]})
    md = ["# Browser research sheet", "", "Open each link by hand, fill the fields in `browser_notes.json`, set `done: true`, "
          "then run `python -m clipforge.research browser-ingest`.", "", f"Allowed values: cover_treatment {COVER}; first_visual {FIRST_VISUAL}; "
          "series_label true/false; transcript_note max 200 chars, your own words (no copied titles or quotes).", ""]
    md += [f"- [{e['video_id']}]({e['url']}) ({e['status']}, score {e['score']})" for e in new]
    md_p.write_text("\n".join(md) + "\n", encoding="utf-8")
    return {"new_entries": len(new), "total_entries": len(entries), "sheet": str(md_p), "notes_file": str(notes_p)}


INSTRUCTIONS = ("For each entry: look at the public Shorts page, then set cover_treatment, series_label (true/false), first_visual and a short "
                "transcript_note in your own words, and finally done=true. Do not paste titles, descriptions or quotes.")


def clean_entry(e):
    """Returns (cleaned, problems). Only done entries are cleaned; free text is shortened and stripped of links."""
    p = []
    if e.get("cover_treatment") not in COVER:
        p.append(f"{e.get('video_id')}: cover_treatment must be one of {COVER}")
    if e.get("first_visual") not in FIRST_VISUAL:
        p.append(f"{e.get('video_id')}: first_visual must be one of {FIRST_VISUAL}")
    if not isinstance(e.get("series_label"), bool):
        p.append(f"{e.get('video_id')}: series_label must be true or false")
    note = URL.sub("", str(e.get("transcript_note") or "")).strip()[:NOTE_LEN]
    return {**e, "transcript_note": note}, p


def _rate(entries, key):
    out = {}
    for grp in ("winner", "loser"):
        g = [e for e in entries if e["status"] == grp]
        vals = {}
        for e in g:
            vals[str(e[key])] = vals.get(str(e[key]), 0) + 1
        out[grp] = {"n": len(g), "counts": vals}
    return out


def ingest(c=None):
    """Aggregate finished entries into browser_summary.json. Invalid entries are reported, not guessed."""
    _, notes_p, summ_p, _ = _paths()
    doc = cache.read_json(notes_p)
    if not doc:
        return {"error": "no browser_notes.json: run browser-sample first"}
    done, problems = [], []
    for e in doc["entries"]:
        if not e.get("done"):
            continue
        cleaned, p = clean_entry(e)
        (problems if p else done).extend(p if p else [cleaned])
    summary = {"sampled": len(doc["entries"]), "completed": len(done),
               "cover_treatment": _rate(done, "cover_treatment"), "first_visual": _rate(done, "first_visual"),
               "series_label": _rate(done, "series_label"),
               "kind": "hypothesis", "note": "Tiny manual sample: treat as hypotheses, never as proof."}
    if done:
        cache.write_json(summ_p, summary)
    return {"completed": len(done), "problems": problems, "written": bool(done)}
