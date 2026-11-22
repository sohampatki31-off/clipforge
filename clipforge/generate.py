"""Everything beyond the title is generated on demand: description, tags, content check, thumbnail."""
from . import config, store, seo, ai, thumbnails

EXTRA = ("hashtags", "hook_type", "metadata_confidence", "metadata_source", "playbook_version", "playbook_source",
         "policy_checks", "exploration", "title_candidates", "metadata_at", "metadata_attempts")


def is_generated(m):
    return m.get("generated", bool(m.get("description")))


def _title_replaceable(m, cfg):
    """The researched title replaces the clip's title unless the owner edited it: i.e. it is still the free creation-time
    placeholder, or it would fail the guardrails (generic, duplicate)."""
    from .research import metadata_guard as g, writer
    if m.get("title_edited"):
        return False
    if m["title"] == seo._template(cfg, {"transcript": m.get("transcript", "")})[0][:100]:
        return True
    titles, _ = writer.recent(m["id"])
    return bool(g.check_title(m["title"], {"transcript": m.get("transcript", ""), "source": m.get("source")}, titles))


def generate_all(cid, force_title=False):
    """force_title: write a fresh title even when the current one is fine (still never overwrites a title the owner edited)."""
    cfg = config.load()
    m = store.load(cid)
    ctx = {"transcript": m.get("transcript", ""), "duration": m["duration"], "source": m["source"],
           "label": m.get("hype_label"), "cid": cid, "note": m.get("owner_note") or ""}
    full = seo.generate(ctx, cfg)
    # the research writer returns the relevance/safety verdict in the same call; the legacy path still asks separately
    verdict = full.get("judge") or ai.judge(cfg["ai"]["gemini_text_model"], m.get("transcript", ""), m["source"].get("title", ""))
    upd = dict(description=full["description"], tags=full["tags"], thumb_text=full["thumb_text"], ai=verdict,
               **{k: full[k] for k in EXTRA if k in full})
    if "playbook_version" in full:
        if (force_title and not m.get("title_edited")) or _title_replaceable(m, cfg):
            upd["title"] = full["title"]
            upd["title_formula"] = full.get("title_formula")
        else:
            from .research import patterns
            upd["title_formula"] = patterns.formula_of(m["title"])
    store.update(cid, **upd)
    if cfg["thumbnail"]["enabled"]:
        try:
            thumbnails.make(cid)
        except Exception as e:
            print("thumbnail failed:", e)
    return store.update(cid, generated=True)


def rewrite(cid, note, text=True, cover=True, progress=None):
    """The owner tells the AI what the clip is really about (and how they want it): a new title + description + tags from that
    note, and/or a new cover drawn from it. The note is kept on the clip, so later re-generations follow it too.
    progress(stage): "text", "plan", then the cover's own stages ("draw", "text")."""
    say = progress or (lambda s: None)
    note = (note or "").strip()
    if not note:
        raise ValueError("write a note first: what happens in the clip / how you want the title or cover")
    store.update(cid, owner_note=note)
    m = store.load(cid)
    if text:
        say("write")
        cfg = config.load()
        full = seo.generate({"transcript": m.get("transcript", ""), "duration": m["duration"], "source": m["source"],
                             "label": m.get("hype_label"), "cid": cid, "note": note}, cfg)
        upd = dict(title=full["title"][:100], description=full["description"], tags=full["tags"], thumb_text=full["thumb_text"],
                   title_edited=True, title_from_note=True, generated=True, **{k: full[k] for k in EXTRA if k in full})
        m = store.update(cid, **upd)
    if cover:
        from . import cover as cover_mod
        say("plan")
        scene, head = cover_mod.from_note(m, note)
        cover_mod.make(cid, headline=head, scene=scene, progress=say)
        m = store.load(cid)
    return m
