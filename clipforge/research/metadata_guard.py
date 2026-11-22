"""Guardrails for generated metadata. Pure functions: each returns a list of problem strings (empty = pass).
Rules come from the spec and YouTube's spam / deceptive-metadata policy: no duplicate or near-duplicate titles, no transcript
dumps, no unsupported leak/confirmed/viral claims, 3-5 hashtags, 5-10 tags, no spoken-word tags."""
import difflib, re
from . import scoring

GENERIC_WORDS = {"insane", "moment", "moments", "crazy", "wild", "clip", "clips", "gameplay", "best", "funny", "amazing",
                 "epic", "video", "shorts", "short", "new", "wow", "omg", "bro", "dude"}
GAME_TOKENS = {"gta", "6", "vi", "grand", "theft", "auto"}
CLAIM_WORDS = ["leaked", "leak", "leaks", "confirmed", "confirms", "viral", "exposed", "officially", "official", "insider",
               "breaking", "just announced", "banned"]
SPAM_HASHTAGS = {"#fyp", "#foryou", "#foryoupage", "#viral", "#trending", "#xyzbca", "#subscribe", "#like", "#follow",
                 "#explorepage", "#trend", "#viralvideo", "#youtubeshorts"}
PROFANITY = {"fuck", "fucking", "fucked", "shit", "bitch", "asshole", "bastard", "dick", "cunt", "nigga", "nigger", "fag",
             "faggot", "retard", "slut", "whore"}
CTA = re.compile(r"\b(subscribe|follow|like|comment|share|turn on|hit the bell|check out|watch the full)\b", re.I)
HASHTAG = re.compile(r"^#[A-Za-z0-9_]{2,40}$")
WORD = re.compile(r"[a-z0-9']+")


def words(s):
    return WORD.findall((s or "").lower())


def _claim_hits(text):
    t = (text or "").lower()
    return [w for w in CLAIM_WORDS if re.search(rf"\b{re.escape(w)}\b", t)]


def supported_claims(ctx):
    """Claim words that genuinely occur in the clip's own source material (transcript / source title)."""
    return set(_claim_hits(f"{ctx.get('transcript', '')} {(ctx.get('source') or {}).get('title', '')}"))


# ---- similarity ------------------------------------------------------------------------------------------------------
def similarity(a, b):
    """Max of token-set Jaccard and character ratio on normalised titles, 0-1."""
    na, nb = scoring.norm_title(a), scoring.norm_title(b)
    if not na or not nb:
        return 0.0
    ta, tb = set(na.split()), set(nb.split())
    jac = len(ta & tb) / len(ta | tb)
    return max(jac, difflib.SequenceMatcher(None, na, nb).ratio())


def most_similar(title, recent):
    best, hit = 0.0, None
    for r in recent:
        s = similarity(title, r)
        if s > best:
            best, hit = s, r
    return best, hit


# ---- titles ----------------------------------------------------------------------------------------------------------
def check_title(title, ctx, recent_titles=(), recent_formulas=(), formula=None, limits=None):
    L = {"title_max": 70, "similarity_threshold": 0.82, "formula_max_streak": 3, "recent_titles": 100, **(limits or {})}
    t = (title or "").strip()
    p = []
    if not t:
        return ["title is empty"]
    if len(t) > 100:
        p.append("title is over 100 characters")
    elif len(t) > L["title_max"]:
        p.append(f"title is over {L['title_max']} characters")
    core = [w for w in words(t) if w not in GAME_TOKENS]
    if len(core) < 2 or all(w in GENERIC_WORDS for w in core):
        p.append("generic title: no concrete event")
    if len(t) < 25 or len(words(t)) < 4:
        p.append("title too short to name a concrete moment (at least 25 characters and 4 words)")
    if re.search(r"(what (?:happened|happens) next|you won'?t believe|wait for it|watch till the end)\W*$", t, re.I):
        p.append("cliche ending (what happened next / you won't believe / wait for it): say the specific thing instead")
    tail = " ".join(words(t)[-3:])
    if len(words(t)) >= 4 and sum(1 for r in recent_titles if " ".join(words(r)[-3:]) == tail) >= 2:
        p.append("same ending as other recent titles: use a different sentence shape")
    letters = [c for c in t if c.isalpha()]
    long_caps = [w for w in re.findall(r"[A-Za-z]{4,}", t) if w.isupper()]
    if letters and (sum(c.isupper() for c in letters) / len(letters) > 0.5 or len(long_caps) >= 2):
        p.append("ALL CAPS")
    if re.search(r"[!?]{2,}|\.{4,}", t):
        p.append("repeated punctuation")
    bad = [w for w in _claim_hits(t) if w not in supported_claims(ctx)]
    if bad:
        p.append(f"unsupported claim: {', '.join(bad)}")
    if set(words(t)) & PROFANITY:
        p.append("profanity in title")
    norm_t = " ".join(w for w in words(t) if w not in GAME_TOKENS)
    transcript = " ".join(words(ctx.get("transcript", "")))
    if len(core) >= 4 and norm_t and norm_t in transcript:
        p.append("title is a raw transcript fragment")
    recent = list(recent_titles)[-int(L["recent_titles"]):]
    s, hit = most_similar(t, recent)
    if s >= L["similarity_threshold"]:
        p.append(f"duplicate or near-duplicate of a recent title (similarity {s:.2f})")
    n = int(L["formula_max_streak"])
    if formula and formula != "plain_label" and len(recent_formulas) >= n and all(f == formula for f in list(recent_formulas)[-n:]):
        p.append(f"formula '{formula}' already used {n} times in a row")
    return p


# ---- description -----------------------------------------------------------------------------------------------------
def _shingles(ws, n):
    return {tuple(ws[i:i + n]) for i in range(len(ws) - n + 1)}


def check_description(prose, ctx):
    """`prose` is the written part only (no source line / hashtags)."""
    p = []
    text = (prose or "").strip()
    if not text:
        return ["description is empty"]
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    if len(sentences) > 2:
        p.append("description is longer than 2 sentences")
    if "#" in text:
        p.append("hashtags belong on their own line, not in the sentences")
    if len(CTA.findall(text)) > 1:
        p.append("more than one call to action")
    dw, tw = words(text), words(ctx.get("transcript", ""))
    if len(dw) >= 8 and len(tw) >= 8:
        sh = _shingles(tw, 5)
        mine = _shingles(dw, 5)
        if mine and len(mine & sh) / len(mine) >= 0.5:
            p.append("description is mostly transcript text")
    if set(dw) & PROFANITY:
        p.append("profanity in description")
    bad = [w for w in _claim_hits(text) if w not in supported_claims(ctx)]
    if bad:
        p.append(f"unsupported claim: {', '.join(bad)}")
    return p


# ---- hashtags and tags -----------------------------------------------------------------------------------------------
def gta_accurate(title, ctx):
    blob = (f"{title} {(ctx.get('source') or {}).get('title', '')} {(ctx.get('source') or {}).get('channel', '')} "
            f"{(ctx.get('source') or {}).get('game', '')} {ctx.get('transcript', '')}")
    return bool(re.search(r"gta ?(6|vi)\b|grand theft auto (6|vi)|vice city", blob.lower()))


def fix_hashtags(tags, title, ctx, limits=None, fillers=()):
    """Normalise, drop spam / duplicates / inaccurate #GTA6, trim to the max and top up from `fillers` (accurate ones) to the min."""
    L = {"hashtags_min": 3, "hashtags_max": 5, **(limits or {})}
    out, seen = [], set()

    def add(h):
        h = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(h).lstrip("#"))
        k = h.lower()
        if not HASHTAG.match(h) or k in seen or k in SPAM_HASHTAGS:
            return
        if k in ("#gta6", "#gtavi", "#gta6gameplay") and not gta_accurate(title, ctx):
            return
        seen.add(k)
        out.append(h)
    for h in tags or []:
        if len(out) < L["hashtags_max"]:
            add(h)
    for h in fillers:
        if len(out) >= L["hashtags_min"]:
            break
        add(h)
    return out


def check_hashtags(tags, title, ctx, limits=None):
    L = {"hashtags_min": 3, "hashtags_max": 5, **(limits or {})}
    p = []
    if not L["hashtags_min"] <= len(tags) <= L["hashtags_max"]:
        p.append(f"need {L['hashtags_min']}-{L['hashtags_max']} hashtags, got {len(tags)}")
    low = [h.lower() for h in tags]
    if len(set(low)) != len(low):
        p.append("duplicate hashtags")
    p += [f"invalid hashtag {h}" for h in tags if not HASHTAG.match(h)]
    p += [f"spam hashtag {h}" for h in tags if h.lower() in SPAM_HASHTAGS]
    if any(h in ("#gta6", "#gtavi", "#gta6gameplay") for h in low) and not gta_accurate(title, ctx):
        p.append("#GTA6 used but the clip does not mention GTA 6")
    return p


def allowed_vocab(ctx, title, base_tags=(), candidates=()):
    """Words a single-word tag may use: game vocabulary, the title, the source title/channel, playbook candidates."""
    src = ctx.get("source") or {}
    v = set(GAME_TOKENS) | {"gaming", "shorts", "gameplay", "clips", "rockstar", "lucia", "jason", "leonida", "trailer", "police",
                            "cops", "heist", "mission", "npc", "npcs", "chase", "stream", "reaction", "glitch", "online", "map"}
    for s in list(base_tags) + list(candidates) + [title, src.get("title", ""), src.get("channel", "")]:
        v |= set(words(s))
    return v


def fix_tags(tags, title, ctx, limits=None, base_tags=(), candidates=()):
    """Drop duplicates, profanity, long or spoken-word tags; trim to the max; top up to the min from base/candidate tags."""
    L = {"tags_min": 5, "tags_max": 10, **(limits or {})}
    vocab = allowed_vocab(ctx, title, base_tags, candidates)
    out, seen = [], set()

    def add(t):
        t = re.sub(r"\s+", " ", str(t).replace("#", "")).strip().lower()
        ws = words(t)
        if (not t or t in seen or len(t) > 30 or len(ws) > 4 or set(ws) & PROFANITY
                or (len(ws) == 1 and ws[0] not in vocab) or CTA.search(t)):
            return
        seen.add(t)
        out.append(t)
    for t in tags or []:
        add(t)
    out = out[:L["tags_max"]]
    seen = set(out)
    for t in list(base_tags) + list(candidates):
        if len(out) >= L["tags_min"]:
            break
        add(t)
    return out[:L["tags_max"]]


def check_tags(tags, title, ctx, limits=None, base_tags=(), candidates=()):
    L = {"tags_min": 5, "tags_max": 10, **(limits or {})}
    p = []
    if not L["tags_min"] <= len(tags) <= L["tags_max"]:
        p.append(f"need {L['tags_min']}-{L['tags_max']} tags, got {len(tags)}")
    if len({t.lower() for t in tags}) != len(tags):
        p.append("duplicate tags")
    vocab = allowed_vocab(ctx, title, base_tags, candidates)
    for t in tags:
        ws = words(t)
        if set(ws) & PROFANITY:
            p.append(f"profanity in tag '{t}'")
        elif len(ws) == 1 and ws[0] not in vocab:
            p.append(f"tag '{t}' looks like a spoken word")
    if sum(len(t) + 1 for t in tags) > 480:
        p.append("tags exceed YouTube's 500 character limit")
    return p


def check_all(meta, ctx, recent_titles=(), recent_formulas=(), formula=None, limits=None, base_tags=(), candidates=()):
    """meta: title, prose, hashtags, tags. Returns {check_name: [problems]} for failing checks only."""
    r = {"title": check_title(meta["title"], ctx, recent_titles, recent_formulas, formula, limits),
         "description": check_description(meta["prose"], ctx),
         "hashtags": check_hashtags(meta["hashtags"], meta["title"], ctx, limits),
         "tags": check_tags(meta["tags"], meta["title"], ctx, limits, base_tags, candidates)}
    return {k: v for k, v in r.items() if v}
