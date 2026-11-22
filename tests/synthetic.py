"""Synthetic research dataset (28 videos, 8 channels) so scoring tests never depend on live YouTube results."""
import datetime

OBSERVED = "2026-11-21T12:00:00Z"
_OBS = datetime.datetime(2026, 11, 21, 12, tzinfo=datetime.timezone.utc)

CHANNELS = {
    "c_big": 2_500_000, "c_mid": 50_000, "c_small": 2_000, "c_tiny": 300, "c_hidden": None,
    "c_a": 15_000, "c_b": 800_000, "c_c": 5_000,
}


def _pub(hours_ago):
    return (_OBS - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def video(vid, ch, title, hours, dur, views, likes=None, comments=None, **kw):
    v = {"id": vid, "channel_id": ch, "title": title, "published_at": _pub(hours), "first_seen": _pub(hours - 1),
         "details": True, "short_like": 10 <= dur <= 180, "duration_s": dur, "views": views,
         "likes": likes if likes is not None else int((views or 0) * 0.04),
         "comments": comments if comments is not None else int((views or 0) * 0.002),
         "live_status": "none", "privacy": "public"}
    v.update(kw)
    return v


def dataset():
    vs = []
    # c_big: 10 steady videos (>= 8, so it gets a channel baseline) + one real outlier
    for i in range(10):
        vs.append(video(f"big{i}", "c_big", f"Big channel clip {i}", 100 + i, 30, 50_000 + i * 3_000))
    vs.append(video("big_out", "c_big", "Big channel breakout", 100, 30, 400_000, likes=30_000, comments=2_500))
    # small channel that over-performs for its size
    vs.append(video("sm_win", "c_small", "Tiny channel hit", 80, 28, 60_000, likes=6_000, comments=700))
    vs.append(video("sm_ok", "c_small", "Tiny channel normal", 82, 30, 40))
    # mid channel: mixed
    for i in range(4):
        vs.append(video(f"mid{i}", "c_mid", f"Mid channel clip {i}", 90 + i, 32, 8_000 + i * 500))
    # tiny channel: duds with almost no views
    for i in range(3):
        vs.append(video(f"dud{i}", "c_tiny", f"Dud clip {i}", 96 + i, 30, i * 3))
    vs.append(video("hid0", "c_hidden", "Hidden subs clip", 95, 31, 1_200))
    vs.append(video("a0", "c_a", "Channel A clip", 97, 29, 2_000))
    vs.append(video("b0", "c_b", "Channel B clip", 99, 30, 90_000))
    vs.append(video("c0", "c_c", "Channel C clip", 98, 30, 700))
    # young video: provisional
    vs.append(video("young", "c_mid", "Posted two hours ago", 2, 30, 500))
    # exclusions
    vs.append(video("long", "c_mid", "Four minute video", 100, 240, 9_000))
    vs.append(video("gone", "c_mid", "Removed video", 100, 30, 10, removed=True))
    vs.append(video("dupe", "c_big", "BIG CHANNEL CLIP 3!!", 101, 30, 52_000))      # same normalised title as big3
    vs.append(video("live", "c_mid", "Live now", 100, 30, 100, live_status="live"))
    vs.append(video("nostats", "c_mid", "Stats hidden", 100, 30, None))
    chans = {k: {"id": k, "subscribers": s} for k, s in CHANNELS.items()}
    return {v["id"]: v for v in vs}, chans
