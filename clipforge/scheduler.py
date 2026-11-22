"""Posting queue (ideas ported from the clipops scheduler): schedule a clip for a time, auto-fill the next free
posting slots, and post whatever is due. YouTube only for now (Instagram needs a Meta app + public video URL).

Rules:
  * only clips that are not already posted / queued can be added
  * at most youtube.max_uploads_per_day queued per local day (YouTube API quota)
  * a failed post is retried twice with backoff, then marked failed (retry button in the UI)
  * "Auto-fill" uses only clips you APPROVED, best first, into queue.times (default 12:00 / 18:00 / 21:00 local time)
Times are the computer's local time zone. Queue file: data/queue.json
"""
import datetime, json, threading, time, uuid
from . import config, store, youtube, poster, autopost, instagram

F = config.DATA / "queue.json"
_lock = threading.Lock()
_state = {"msg": "idle"}
_blocked_until = None          # set when YouTube says the channel hit its daily upload limit
BLOCK_HOURS = 3
MAX_ATTEMPTS = 3
BACKOFF_MIN = 5
UTC = datetime.timezone.utc
ACTIVE = ("scheduled", "posting", "uploaded")   # uploaded = already on YouTube, waiting for its publish time


def _tz():
    return datetime.datetime.now().astimezone().tzinfo


def _now():
    return datetime.datetime.now(UTC)


def _iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _load():
    try:
        return json.loads(F.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save(items):
    F.parent.mkdir(parents=True, exist_ok=True)
    F.write_text(json.dumps(items, indent=1), encoding="utf-8")


def spread(n, start="09:00"):
    """n posting times spread evenly over the full 24 hours, beginning at `start` (6 -> every 4 h from 09:00)."""
    h, m = (int(x) for x in start.split(":"))
    base = h * 60 + m
    return sorted({f"{(base + round(i * 1440 / n)) % 1440 // 60:02d}:{(base + round(i * 1440 / n)) % 1440 % 60:02d}" for i in range(n)})


def _cfg():
    cfg = config.load()
    q = cfg.get("queue") or {}
    max_day = int(cfg["youtube"].get("max_uploads_per_day", 6))
    per_day = max(1, min(int(q.get("per_day", max_day)), max_day))
    return {"times": q.get("times") or spread(per_day, q.get("start", "09:00")), "per_day": per_day, "max_day": max_day,
            "custom_times": bool(q.get("times")), "start": q.get("start", "09:00"),
            "ahead_days": max(1, int(q.get("upload_ahead_days", 7))), "windows": q.get("windows") or None}


def status():
    return dict(_state)


def items():
    out = []
    for it in sorted(_load(), key=lambda x: x["at"]):
        try:
            title = store.load(it["cid"])["title"]
        except Exception:
            title = "(clip deleted)"
        out.append({**it, "title": title})
    return out


def _count_day(items_, day, tz):
    return sum(1 for i in items_ if i["status"] in ACTIVE and _parse(i["at"]).astimezone(tz).date() == day)


def schedule(cid, at, privacy=None):
    m = store.load(cid)
    if m.get("status") == "posted":
        raise ValueError("this clip is already posted (use 'Mark as not posted' first if you deleted it)")
    tz, now = _tz(), _now()
    when = _parse(at.strip())
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
    when = when.astimezone(UTC)
    if when < now - datetime.timedelta(minutes=1):
        raise ValueError("that time is in the past")
    if when > now + datetime.timedelta(days=365):
        raise ValueError("that time is more than a year away")
    with _lock:
        its = _load()
        if any(i["cid"] == cid and i["status"] in ACTIVE for i in its):
            raise ValueError("this clip is already in the queue")
        cap = _cfg()["max_day"]
        if _count_day(its, when.astimezone(tz).date(), tz) >= cap:
            raise ValueError(f"daily limit reached: {cap} posts queued for that day (YouTube API quota)")
        if privacy in ("private", "unlisted", "public"):
            store.update(cid, privacy=privacy)
        it = {"id": uuid.uuid4().hex[:8], "cid": cid, "at": _iso(when), "status": "scheduled", "attempts": 0,
              "next_attempt_at": _iso(now), "error": None, "created": _iso(now)}
        its.append(it)
        _save(its)
        return it


def unqueue_clip(cid):
    """A clip was un-approved: drop its waiting queue entry."""
    with _lock:
        its = _load()
        for i in its:
            if i["cid"] == cid and i["status"] == "scheduled":
                i["status"] = "cancelled"
        _save(its)


def _set(qid, **kw):
    with _lock:
        its = _load()
        for i in its:
            if i["id"] == qid:
                i.update(kw)
        _save(its)


def cancel(qid):
    _set(qid, status="cancelled")


def retry(qid):
    _set(qid, status="scheduled", attempts=0, error=None, next_attempt_at=_iso(_now()))


def plan_slots(times, days, per_day, now, taken):
    """Future slots from the preferred times, at most per_day a day, >=30 min from existing posts, none in the next 10 min.
    A day's slots are used in order of the day's start time, so with 24 h spreading the first clip goes to the soonest slot."""
    tz, out = _tz(), []
    start = now.astimezone(tz).date()
    for d in range(days):
        day = start + datetime.timedelta(days=d)
        used = sum(1 for t in taken if t.astimezone(tz).date() == day)
        for hhmm in sorted(times):
            if used >= per_day:
                break
            h, mi = (int(x) for x in hhmm.split(":"))
            slot = datetime.datetime(day.year, day.month, day.day, h, mi, tzinfo=tz).astimezone(UTC)
            if slot < now + datetime.timedelta(minutes=10):
                continue
            if any(abs((slot - t).total_seconds()) <= 1800 for t in taken + out):
                continue
            out.append(slot)
            used += 1
    return out


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def window_times(day, windows):
    """Posting times (local, tz-aware) for one calendar day from queue.windows ({mon: [[start, end, count], ...], ...}).
    A window's `count` posts are spread evenly inside it and each is nudged a few minutes (stable for that day) so the
    channel does not post at robotic :00 marks; every time stays inside its window."""
    tz, out = _tz(), []
    for wi, (start, end, count) in enumerate(windows.get(DAYS[day.weekday()]) or []):
        (h1, m1), (h2, m2) = ((int(x) for x in s.split(":")) for s in (start, end))
        a, b = h1 * 60 + m1, h2 * 60 + m2
        for k in range(int(count)):
            mid = a + (k + 0.5) * (b - a) / int(count)
            nudge = (day.toordinal() * 31 + wi * 13 + k * 17) % 15 - 7
            minute = int(min(max(mid + nudge, a), b))
            out.append(datetime.datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=tz))
    return sorted(out)


def plan_slots_windows(windows, days, now, taken):
    """Future slots from the daily windows: none in the next 10 min, >=30 min from existing posts."""
    tz, out = _tz(), []
    start = now.astimezone(tz).date()
    for d in range(days):
        for local in window_times(start + datetime.timedelta(days=d), windows):
            slot = local.astimezone(UTC)
            if slot < now + datetime.timedelta(minutes=10):
                continue
            if any(abs((slot - t).total_seconds()) <= 1800 for t in taken + out):
                continue
            out.append(slot)
    return out


def reschedule_to_windows(dry_run=False):
    """Move every waiting post (scheduled, or already uploaded to YouTube and waiting for its publish time) into the
    daily windows, earliest first. Uploaded ones are changed on YouTube too (their publish time). Nothing posted is touched."""
    c, now = _cfg(), _now()
    if not c["windows"]:
        return {"error": "no queue.windows in config.yaml"}
    its = _load()
    moving = sorted([i for i in its if i["status"] in ("scheduled", "uploaded") and _parse(i["at"]) > now + datetime.timedelta(minutes=15)],
                    key=lambda i: i["at"])
    ids = {i["id"] for i in moving}
    taken = [_parse(i["at"]) for i in its if i["status"] in ACTIVE and i["id"] not in ids]
    slots = plan_slots_windows(c["windows"], 30, now, taken)
    plan = [{"id": i["id"], "cid": i["cid"], "status": i["status"], "from": i["at"], "to": _iso(s)} for i, s in zip(moving, slots)]
    if dry_run:
        return {"plan": plan}
    for p in plan:
        if p["status"] == "uploaded":
            vid = store.load(p["cid"]).get("youtube_id")
            if vid:
                youtube.set_publish_at(vid, p["to"])
        _set(p["id"], at=p["to"])
    return {"moved": len(plan), "plan": plan}


def autofill(days=14, per_day=None):
    """Queue this app's approved, unposted, not-yet-queued clips (best first) into the next free slots."""
    c, now = _cfg(), _now()
    per_day = min(int(per_day or c["per_day"]), c["max_day"])
    if not c["custom_times"]:
        c["times"] = spread(per_day, c["start"])      # cover the whole 24 h, not just a few slots
    its = _load()
    queued = {i["cid"] for i in its if i["status"] in ACTIVE}
    taken = [_parse(i["at"]) for i in its if i["status"] in ACTIVE]
    clips = [x for x in autopost.candidates() if x.get("approved") and x["id"] not in queued]
    if c["windows"]:                                  # queue.windows wins over per_day/times
        slots = plan_slots_windows(c["windows"], max(1, min(int(days), 30)), now, taken)
    else:
        slots = plan_slots(c["times"], max(1, min(int(days), 30)), per_day, now, taken)
    created, skipped = [], []
    for clip, slot in zip(clips, slots):
        try:
            created.append(schedule(clip["id"], _iso(slot))["id"])
        except ValueError as e:
            skipped.append({"clip": clip["id"], "reason": str(e)})
    if len(clips) > len(slots):
        skipped.append({"clip": None, "reason": f"{len(clips) - len(slots)} approved clip(s) did not fit in the next {days} days"})
    return {"created": len(created), "skipped": skipped, "approved_waiting": len(clips)}


def _run_one(it):
    qid, cid = it["id"], it["cid"]
    try:
        if store.load(cid).get("status") == "posted":
            _set(qid, status="cancelled", error="already posted")
            return
        when = _parse(it["at"])
        if when > _now() + datetime.timedelta(minutes=3):       # future: YouTube publishes it itself at that time
            poster.post(cid, publish_at=_iso(when))
            _set(qid, status="uploaded", error=None)
        else:
            poster.post(cid)
            _set(qid, status="posted", error=None)
    except Exception as e:
        msg = str(e)[:300]
        try:
            if store.load(cid).get("status") == "posted":      # upload actually finished
                _set(qid, status="posted", error=None)
                return
        except Exception:
            pass
        if "uploadLimitExceeded" in msg or "exceeded the number of videos" in msg:   # channel-wide daily limit: pause everything
            global _blocked_until
            _blocked_until = _now() + datetime.timedelta(hours=BLOCK_HOURS)
            _set(qid, status="scheduled", next_attempt_at=_iso(_blocked_until),
                 error="YouTube's daily upload limit for this channel was reached. Retrying automatically in a few hours.")
        elif "Another upload is in progress" in msg:               # not this clip's fault: try again soon
            _set(qid, status="scheduled", next_attempt_at=_iso(_now() + datetime.timedelta(minutes=2)))
        elif "metadata unavailable" in msg:                        # text model busy / out of quota: hold the clip, never post junk
            _set(qid, status="scheduled", next_attempt_at=_iso(_now() + datetime.timedelta(hours=1)), error=msg)
        elif it["attempts"] + 1 < MAX_ATTEMPTS and "limit reached" not in msg:
            _set(qid, status="scheduled", attempts=it["attempts"] + 1, error=msg,
                 next_attempt_at=_iso(_now() + datetime.timedelta(minutes=BACKOFF_MIN * 2 ** it["attempts"])))
        else:
            _set(qid, status="failed", attempts=it["attempts"] + 1, error=msg)


IG_MAX_LATE_H = 36      # a Reel more than this many hours past its slot is marked "missed" instead of posted late
IG_MIN_GAP_MIN = 25     # never two Reels closer than this: after the laptop was off, late ones go out one at a time, in slot order


def _ig_tick():
    """Publish to Instagram at each slot time (Instagram has no scheduled publish in its API, so this needs the server running)."""
    if not instagram.configured() or not config.load().get("instagram", {}).get("auto_post", False):
        return False                                    # off unless config.yaml has instagram.auto_post: true
    from . import cloudsync
    if cloudsync.enabled():
        return False                                    # cloud mode: the Cloudflare Worker posts, never two posters
    now = _now()
    items_ = sorted(_load(), key=lambda x: x["at"])                    # oldest slot first
    last = max((_parse(x["ig_at"]) for x in items_ if x.get("ig_at")), default=None)
    if last and now - last < datetime.timedelta(minutes=IG_MIN_GAP_MIN):
        return False
    for i in items_:
        if i["status"] not in ("uploaded", "posted") or i.get("ig") in ("posted", "failed", "missed"):
            continue
        at = _parse(i["at"])
        if at > now or _parse(i.get("ig_next_at") or i["at"]) > now:
            continue
        try:
            if store.load(i["cid"]).get("instagram_id"):
                _set(i["id"], ig="posted", ig_at=_iso(_now()))
                continue
        except Exception:
            continue
        if now - at > datetime.timedelta(hours=IG_MAX_LATE_H):
            _set(i["id"], ig="missed", ig_error="server was off at this slot; use 'Post to Instagram' on the clip")
            continue
        try:
            instagram.publish(i["cid"])
            _set(i["id"], ig="posted", ig_error=None, ig_at=_iso(_now()))
        except Exception as e:
            n = i.get("ig_attempts", 0) + 1
            msg = str(e)[:250]
            if n >= 3:
                _set(i["id"], ig="failed", ig_attempts=n, ig_error=msg)
            else:
                _set(i["id"], ig_attempts=n, ig_error=msg, ig_next_at=_iso(now + datetime.timedelta(minutes=10 * n)))
        return True
    return False


def tick():
    """Upload the next clip whose go-live time is within `upload_ahead_days` (YouTube publishes it at its time, even if this
    computer is off). Returns True if it did work, so the loop can continue quickly."""
    try:
        if _ig_tick():
            return True
    except Exception as e:
        print("instagram tick failed:", e)
    if not youtube.authed():
        _state["msg"] = "connect YouTube first"
        return False
    now, c = _now(), _cfg()
    if _blocked_until and now < _blocked_until:
        _state["msg"] = "YouTube daily upload limit reached - paused until " + _blocked_until.astimezone(_tz()).strftime("%H:%M")
        return False
    for i in _load():                                          # scheduled-on-YouTube items whose time has passed are now live
        if i["status"] == "uploaded" and _parse(i["at"]) <= now:
            _set(i["id"], status="posted")
    its = _load()
    horizon = now + datetime.timedelta(days=c["ahead_days"])
    due = [i for i in its if i["status"] == "scheduled" and _parse(i["next_attempt_at"]) <= now and _parse(i["at"]) <= horizon]
    pend = sum(1 for i in its if i["status"] == "scheduled")
    up = sum(1 for i in its if i["status"] == "uploaded")
    _state["msg"] = f"{up} on YouTube, {pend} waiting" if (pend or up) else "nothing queued"
    if not due:
        return False
    if len(youtube.posts_since(24)) >= c["max_day"]:
        _state["msg"] += " - daily upload limit reached, resuming later"
        return False
    it = sorted(due, key=lambda x: x["at"])[0]
    _set(it["id"], status="posting")
    _state["msg"] = f"uploading {it['cid']}"
    _run_one(it)
    return True


def loop():
    for i in _load():                       # items that only hit the channel upload limit are not real failures
        if i["status"] == "scheduled" and "daily upload limit" in (i.get("error") or "") or "uploadLimitExceeded" in (i.get("error") or ""):
            _set(i["id"], attempts=0, error=None, next_attempt_at=_iso(_now()))
    for i in _load():                       # a crash mid-post leaves 'posting': check it, don't blindly repost
        if i["status"] == "posting":
            try:
                ok = store.load(i["cid"]).get("status") == "posted"
            except Exception:
                ok = False
            _set(i["id"], status="posted" if ok else "failed", error=None if ok else "interrupted - check YouTube Studio, then use Retry")
    while True:
        busy = False
        try:
            busy = tick()
        except Exception as e:
            _state["msg"] = f"error: {str(e)[:120]}"
        time.sleep(5 if busy else 30)


def start():
    threading.Thread(target=loop, daemon=True).start()
