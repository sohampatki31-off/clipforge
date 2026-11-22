"""Query packs. The weekly pack is the spec's 30 GTA 6 queries; the daily pack rotates a slice of them."""
import datetime

QUERIES = [
    "GTA 6 shorts", "GTA 6 clips", "GTA 6 gameplay shorts", "GTA 6 funny moments", "GTA 6 funniest moments",
    "GTA 6 insane moment", "GTA 6 best moments", "GTA 6 gameplay highlights", "GTA 6 livestream clips",
    "GTA 6 stream highlights", "GTA 6 reaction", "GTA 6 streamer reaction", "GTA 6 police chase", "GTA 6 heist",
    "GTA 6 mission", "GTA 6 fails", "GTA 6 glitches", "GTA 6 chaos", "GTA 6 unexpected moment", "GTA 6 hidden detail",
    "GTA 6 secrets", "GTA 6 NPC reaction", "GTA 6 NPCs", "GTA 6 Lucia Jason", "GTA 6 Vice City gameplay",
    "GTA 6 online gameplay", "GTA 6 first mission", "GTA 6 trailer reaction shorts", "GTA 6 funny clip vertical",
    "GTA 6 viral gaming clip",
]
GAMING_QUERIES = [          # general gaming Shorts (not GTA): what formats and metadata break out across the genre
    "gaming shorts", "funny gaming moments shorts", "gaming clips shorts", "streamer clips shorts", "best gaming clips",
    "insane gaming moment", "gaming fails shorts", "clutch moment shorts", "streamer reaction shorts", "gaming highlights shorts",
    "rage moment shorts", "unexpected gaming moment", "gaming glitch shorts", "viral gaming clip", "open world game shorts",
]
EVERGREEN = QUERIES[:6]      # relevance-ordered, no date window; appended last so a call cap drops them first


def _rfc3339(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plan(pack, now=None, max_calls=None, recent_days=30, daily_recent_days=3, daily_queries=10):
    """Ordered list of search specs {q, order, published_after, published_before, pack}. One page each."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    out = []
    if pack == "weekly":
        after = _rfc3339(now - datetime.timedelta(days=recent_days))
        out = [{"q": q, "order": "date", "published_after": after, "published_before": _rfc3339(now)} for q in QUERIES]
        out += [{"q": q, "order": "relevance"} for q in EVERGREEN]
    elif pack == "gaming":      # one page per query, newest first within the recent window; kept apart from the GTA analysis
        after = _rfc3339(now - datetime.timedelta(days=recent_days))
        out = [{"q": q, "order": "date", "published_after": after, "published_before": _rfc3339(now)} for q in GAMING_QUERIES]
    elif pack == "daily":
        n = max(1, min(int(daily_queries), len(QUERIES)))
        start = (now.date().toordinal() * n) % len(QUERIES)         # rotates so every query is hit every few days
        after = _rfc3339(now - datetime.timedelta(days=daily_recent_days))
        out = [{"q": QUERIES[(start + i) % len(QUERIES)], "order": "date", "published_after": after,
                "published_before": _rfc3339(now)} for i in range(n)]
    else:
        raise ValueError(f"unknown pack: {pack}")
    for s in out:
        s["pack"] = pack
    return out[:max_calls] if max_calls else out
