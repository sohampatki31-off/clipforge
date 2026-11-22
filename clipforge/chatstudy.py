"""Study where a stream's chat explodes and what people write when it does (Hindi / Hinglish / Marathi / English).
Input: chat files with one {"t": seconds-or-ISO-time, "m": text} per line (no author names), from clipforge.chatrec (live) or from a
chat replay (clipops). For each stream it finds the chat spikes (messages per 10 s far above the local normal), the words and emoji
that rise at those moments (lift against the rest of the stream), how much of each reaction type (laughter, shock, hype, fail, clip
requests) shows up in spikes, and, when clipops' per-second audio loudness exists, how long after a loud moment the chat reacts.
    python -m clipforge.chatstudy            # studies every file under data/chat/ and writes data/research/chat_study.md + chat_lexicon.json"""
import datetime, json, math, re, sys, unicodedata
from collections import Counter
from pathlib import Path
import numpy as np
from . import config

BIN = 10                                     # seconds per bin
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2764\U0001F900-\U0001F9FF]")
WORD = re.compile(r"[\w\u0900-\u097F']+", re.U)
REACTIONS = {                                # seed lists, checked on the stream's own spikes; the data adds more
    "laughter": r"\b(ha){2,}|\bhehe|\blol|\blmao|\blmfao|\brofl|\bxd\b|😂|🤣|😆|हा\s?हा|\bhasi|\bhasna",
    "shock": r"\bomg\b|\bwtf\b|\bwhat the\b|\bkya\b|\barre+\b|\barey\b|\bbhai+\b|\bbro+\b|😱|😮|🤯|\bnahi+\b|\bnhi\b|\bkay\b|\bapratim",
    "hype": r"\bop\b|\bgg\b|\bfire\b|\bsahi\b|\bmast\b|\bjhakaas\b|\bzakkas\b|\bpoggers\b|\blegend\b|🔥|💪|👏|\bgoat\b|\bw\b",
    "fail": r"\brip\b|\bmar gaya\b|\bmara\b|\bcrash|\bdead\b|\bgaya\b|💀|☠|😭|\bfail|\bghanta\b|\bkhatam\b",
    "clip_request": r"\bclip\b|\bclip (it|this|kar|karo)\b|\bclipper\b|\bclips\b",
}
MIN_COUNT = 4


def load(path):
    """-> sorted list of (seconds, text). ISO times (live recording) become seconds from the first message."""
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        t = o.get("t")
        if isinstance(t, str):
            try:
                t = datetime.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
        if t is not None and o.get("m"):
            rows.append((float(t), str(o["m"])))
    rows.sort()
    if rows and rows[0][0] > 1e9:                       # absolute clock time: make it relative to the first message
        t0 = rows[0][0]
        rows = [(t - t0, m) for t, m in rows]
    return rows


def dedupe(rows, window=3.0, max_repeat=4):
    """Drop copy-paste spam: the same text more than max_repeat times inside `window` seconds counts as one burst."""
    out, recent = [], {}
    for t, m in rows:
        key = m.strip().lower()
        hist = [x for x in recent.get(key, []) if t - x <= window]
        hist.append(t)
        recent[key] = hist
        if len(hist) <= max_repeat:
            out.append((t, m))
    return out


BEGGING = re.compile(r"giveaway|give away|transfer|ups?i|paytm|phonepe|gpay|ps5|de do|de dijiye|bhej|send me|please.*(pin|reply|notice)|"
                     r"notice me|first$|har har mahadev|birthday|subscribe|follow me|join.*(discord|telegram)|saving ?a[ck]+ount|bank|pin", re.I)


def clean(rows, max_copies=5):
    """Keep only organic messages: drop begging / giveaway / birthday-wish text and anything pasted `max_copies` or more times."""
    counts = Counter(re.sub(r"\s+", " ", m.strip().lower()) for _, m in rows)
    return [(t, m) for t, m in rows if counts[re.sub(r"\s+", " ", m.strip().lower())] < max_copies and not BEGGING.search(m)]


def tokens(text):
    """Distinct lowercase words (Latin, Devanagari) and emoji in one message; stretched letters are squeezed (waaay -> waay)."""
    t = unicodedata.normalize("NFKC", text).lower()
    t = re.sub(r"(.)\1{2,}", r"\1\1", t)
    out = set(w for w in WORD.findall(t) if len(w) > 1 or "\u0900" <= w <= "\u097F")
    out |= set(EMOJI.findall(t))
    return out


def rate_series(rows, bin_s=BIN):
    n = int(rows[-1][0] // bin_s) + 1 if rows else 0
    c = np.zeros(max(n, 1))
    for t, _ in rows:
        c[int(t // bin_s)] += 1
    return c


def spikes(c, bin_s=BIN, ratio=2.5, min_gap_s=60, top=25):
    """Chat explosions: a bin well above the median of the surrounding 10 minutes AND above the stream's busy level."""
    if len(c) < 12:
        return []
    half = 30
    med = np.array([np.median(c[max(0, i - half):i + half + 1]) for i in range(len(c))])
    floor = max(5.0, np.percentile(c, 90))
    cand = [i for i in range(len(c)) if c[i] >= max(floor, ratio * max(med[i], 1.0))
            and c[i] >= c[max(0, i - 1)] and c[i] >= c[min(len(c) - 1, i + 1)]]
    cand.sort(key=lambda i: -(c[i] / max(med[i], 1.0)) * math.log1p(c[i]))
    chosen = []
    for i in cand:
        if all(abs(i - j) * bin_s >= min_gap_s for j in chosen):
            chosen.append(i)
    return [{"t": int(i * bin_s), "count": int(c[i]), "normal": float(med[i]), "ratio": round(float(c[i] / max(med[i], 1.0)), 1)}
            for i in chosen[:top]]


def lift_table(rows, sp, window=20, top=25):
    """Tokens that are much more common in the +-window seconds around spikes than in the rest of the stream."""
    spans = [(s["t"] - window, s["t"] + BIN + window) for s in sp]
    inside = lambda t: any(a <= t <= b for a, b in spans)
    ins, out = Counter(), Counter()
    n_in = n_out = 0
    for t, m in rows:
        tk = tokens(m)
        if inside(t):
            ins.update(tk); n_in += 1
        else:
            out.update(tk); n_out += 1
    res = []
    for tok, c in ins.items():
        if c < MIN_COUNT:
            continue
        f_in, f_out = c / max(n_in, 1), (out.get(tok, 0) + 0.5) / max(n_out, 1)
        res.append({"token": tok, "in_spikes": c, "lift": round(f_in / f_out, 1), "score": (f_in / f_out) * math.log(c + 1)})
    res.sort(key=lambda r: -r["score"])
    return [{k: v for k, v in r.items() if k != "score"} for r in res[:top]], n_in, n_out


def reaction_shares(rows, sp, window=20):
    spans = [(s["t"] - window, s["t"] + BIN + window) for s in sp]
    inside = lambda t: any(a <= t <= b for a, b in spans)
    res = {}
    for name, rx in REACTIONS.items():
        r = re.compile(rx, re.I)
        a = [bool(r.search(m)) for t, m in rows if inside(t)]
        b = [bool(r.search(m)) for t, m in rows if not inside(t)]
        pa, pb = (sum(a) / max(len(a), 1)), (sum(b) / max(len(b), 1))
        res[name] = {"in_spikes_pct": round(100 * pa, 1), "elsewhere_pct": round(100 * pb, 1), "lift": round(pa / pb, 1) if pb else None}
    return res


def chat_lag(rows, rms, max_lag=45):
    """Seconds by which the chat's message rate trails the stream's loudness (best cross-correlation), and how strong it is."""
    n = min(len(rms), int(rows[-1][0]) + 1)
    if n < 600:
        return None
    rate = np.zeros(n)
    for t, _ in rows:
        if int(t) < n:
            rate[int(t)] += 1
    k = np.ones(5) / 5
    a = np.convolve(rms[:n], k, "same")
    b = np.convolve(rate, k, "same")
    a = (a - a.mean()) / (a.std() or 1)
    b = (b - b.mean()) / (b.std() or 1)
    best = max(range(0, max_lag + 1), key=lambda L: float(np.mean(a[:n - L] * b[L:])))
    return {"lag_s": best, "correlation": round(float(np.mean(a[:n - best] * b[best:])), 2)}


def study(path, rms=None):
    raw = dedupe(load(path))
    rows = clean(raw)
    if len(rows) < 50:
        return {"file": str(path), "messages": len(raw), "note": "too few messages yet"}
    c = rate_series(rows)
    sp = spikes(c)
    lifts, n_in, n_out = lift_table(rows, sp)
    return {"file": Path(path).parent.name if Path(path).name == "chat.jsonl" else Path(path).stem, "messages": len(rows),
            "raw_messages": len(raw), "removed_pct": round(100 * (1 - len(rows) / len(raw))),
            "minutes": round(rows[-1][0] / 60), "msgs_per_min": round(60 * len(rows) / max(rows[-1][0], 1), 1),
            "typical_per_10s": float(np.median(c)), "busiest_per_10s": int(c.max()), "spikes": sp, "spike_messages": n_in,
            "rising_words": lifts, "reactions": reaction_shares(rows, sp), "audio_lag": chat_lag(rows, rms) if rms is not None else None}


def report(results):
    L = ["# Chat study: where the chat explodes and what it says", f"Written {datetime.datetime.now():%Y-%m-%d %H:%M}. Counts are messages after "
         "removing copy-paste spam. 'lift' = how many times more common a word is around chat spikes than in the rest of the stream.", ""]
    for r in results:
        L += [f"## {r['file']}", ""]
        if r.get("note"):
            L += [f"{r['messages']} messages: {r['note']}", ""]
            continue
        L += [f"- {r['raw_messages']:,} messages; {r['removed_pct']}% removed as giveaway/begging/copy-paste spam, {r['messages']:,} organic ones left over {r['minutes']} min ({r['msgs_per_min']} a minute); typical {r['typical_per_10s']:.0f} per 10 s, "
              f"busiest {r['busiest_per_10s']} per 10 s; {len(r['spikes'])} chat explosions found",
              ("- the chat trails the loudness by about %s s (correlation %s)" % (r["audio_lag"]["lag_s"], r["audio_lag"]["correlation"])) if r.get("audio_lag") else "",
              "", "Reaction types: share of messages in explosions vs the rest of the stream", "",
              "| type | in explosions | elsewhere | lift |", "|---|---|---|---|"]
        L += [f"| {k} | {v['in_spikes_pct']}% | {v['elsewhere_pct']}% | {v['lift']} |" for k, v in r["reactions"].items()]
        L += ["", "Words and emoji that rise at the explosions: " + ", ".join(f"{w['token']} (x{w['lift']}, {w['in_spikes']})" for w in r["rising_words"][:18]), "",
              "Biggest explosions (time in the stream, messages per 10 s, how many times the normal level):", ""]
        L += [f"- {s['t'] // 3600}:{s['t'] % 3600 // 60:02d}:{s['t'] % 60:02d}  {s['count']} msgs, x{s['ratio']}" for s in r["spikes"][:10]] + [""]
    return "\n".join(x for x in L if x is not None)


def lexicon(results, top=40):
    """Words that rise at chat explosions in at least two different streams, with their typical lift."""
    seen = {}
    for r in results:
        for w in r.get("rising_words", []):
            seen.setdefault(w["token"], []).append(w["lift"])
    shared = sorted(((t, round(sum(v) / len(v), 1), len(v)) for t, v in seen.items() if len(v) >= 2), key=lambda x: (-x[2], -x[1]))
    return {"words_rising_in_2plus_streams": [{"token": t, "avg_lift": l, "streams": n} for t, l, n in shared[:top]],
            "reaction_seed_patterns": REACTIONS}


def main():
    root = config.DATA / "chat"
    files = sorted(root.glob("*.jsonl")) + sorted(root.glob("vod/*/chat.jsonl"))
    results = []
    for f in files:
        rms = None                                        # chat-only study (an optional per-second loudness series can be passed to study())
        results.append(study(f, rms))
    out = config.DATA / "research"
    out.mkdir(parents=True, exist_ok=True)
    (out / "chat_study.md").write_text(report(results), encoding="utf-8")
    (out / "chat_lexicon.json").write_text(json.dumps({"streams": results, **lexicon(results)}, ensure_ascii=False, indent=1), encoding="utf-8")
    return results


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for r in main():
        print(r["file"], "|", r["messages"], "messages", "|", len(r.get("spikes", [])), "explosions")
    print("written:", config.DATA / "research" / "chat_study.md")
