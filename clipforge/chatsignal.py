"""Chat as a clip-picking signal for live streams. The recorded chat of a stream (clipforge.chatrec: one {"t": UTC time, "m": text}
per line in data/chat/<video id>.jsonl) becomes a per-second score for one recorded chunk: how much ORGANIC chat there is (copy-paste
and begging/giveaway text removed, see chatstudy.clean) and a bit more weight for messages that look like a reaction. The viewers
type a few seconds after the thing happened, so the score is shifted earlier by CHAT_LAG seconds.
Chunk files are named chunk_YYYYMMDD-HHMMSS.ts in the recorder's local time; that is where the chunk's clock starts."""
import datetime, re
from pathlib import Path
import numpy as np
from . import chatstudy, config

CHAT_LAG = 8
REACTION = re.compile("|".join(chatstudy.REACTIONS[k] for k in ("laughter", "shock", "hype", "fail")), re.I)


def chunk_start(path):
    """Unix time at which a recorded chunk begins (from its file name), or None."""
    m = re.search(r"chunk_(\d{8})-(\d{6})", Path(path).name)
    if not m:
        return None
    return datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").astimezone().timestamp()


def chat_file_for(path):
    """The chat recording that belongs to the stream folder a chunk sits in (the video id is part of the folder name)."""
    folder = Path(path).parent.name.lower()
    for f in (config.DATA / "chat").glob("*.jsonl"):
        if f.stem.lower() in folder:
            return f
    return None


def events_for(path, seconds):
    """[(seconds from the start of the chunk, text)] for the chunk, from the stream's chat recording ([] if there is none)."""
    t0, f = chunk_start(path), chat_file_for(path)
    if t0 is None or f is None:
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            import json
            o = json.loads(line)
            t = datetime.datetime.fromisoformat(o["t"].replace("Z", "+00:00")).timestamp() - t0
        except (ValueError, KeyError):
            continue
        if -CHAT_LAG <= t <= seconds + CHAT_LAG:
            out.append((t, o.get("m", "")))
    return out


def series(events, n, lag=CHAT_LAG):
    """Per-second organic-chat score (0..1) for a chunk n seconds long; zeros when there is not enough chat to mean anything."""
    rows = chatstudy.clean(chatstudy.dedupe(sorted((t, m) for t, m in events if m)))
    if len(rows) < 30 or n <= 0:
        return np.zeros(max(n, 0))
    c = np.zeros(n + lag + 1)
    for t, m in rows:
        i = int(t)
        if 0 <= i < len(c):
            c[i] += 1.5 if REACTION.search(m) else 1.0
    c = np.convolve(c, np.ones(5) / 5, mode="same")
    c = c[lag:lag + n]                                   # chat at second t+lag describes what happened at second t
    lo, hi = np.percentile(c, 10), np.percentile(c, 99)
    return np.clip((c - lo) / (hi - lo + 1e-9), 0, 1) if hi > lo else np.zeros(n)
