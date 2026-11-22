"""Manual posting plan: YOU set the order of the approved clips and how many posts each day gets (5-10); the planner puts the
clips, in that order, into that day's posting windows (queue.windows in config.yaml - the same windows as before, a day with
more posts just gets them spread inside the same windows) and then writes the plan into the posting queue.

  * order and per-day counts live in data/plan.json
  * clips already uploaded to YouTube as scheduled (private, waiting for their publish time) get their publish time changed
    on YouTube; nothing already live is touched
  * a post due in the next LOCK_MIN minutes, or one being uploaded right now, is left where it is
Also: imports the clips approved in clipops into ClipForge (import_clipops) so both tools' clips are planned together."""
import datetime, json, shutil, subprocess, threading, time, urllib.request
from pathlib import Path
from . import config, scheduler, store, youtube

F = config.DATA / "plan.json"
LOCK_MIN = 20
DAY_MIN, DAY_MAX = 0, 10
CLIPOPS = "http://localhost:8765"
_lock = threading.Lock()


def _load():
    try:
        d = json.loads(F.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("order", [])
    d.setdefault("days", {})
    return d


def _save(d):
    F.parent.mkdir(parents=True, exist_ok=True)
    F.write_text(json.dumps(d, indent=1), encoding="utf-8")


def _windows():
    return scheduler._cfg()["windows"] or {}


def default_count(day):
    return sum(int(w[2]) for w in _windows().get(scheduler.DAYS[day.weekday()]) or [])


def split_count(wins, n):
    """Spread n posts over a day's windows in proportion to their normal counts (largest remainder; ties go to the later,
    prime-time window). [[start, end, count], ...] -> same windows with new counts."""
    base = [int(w[2]) for w in wins]
    tot = sum(base) or len(wins)
    if not wins or n <= 0:
        return [[w[0], w[1], 0] for w in wins]
    share = [n * (b or 1) / tot for b in base]
    cnt = [int(s) for s in share]
    rest = sorted(range(len(wins)), key=lambda i: (-(share[i] - cnt[i]), -i))
    for i in rest[:n - sum(cnt)]:
        cnt[i] += 1
    return [[w[0], w[1], c] for w, c in zip(wins, cnt)]


# The 5th post of a day goes OUTSIDE the usual windows, at a random time from these (local clock): afternoon, night, just after
# midnight or early morning. queue.extra_slot: true in config.yaml turns it on; queue.extra_windows [[start, end], ...] changes the list.
EXTRA_DEFAULT = [["15:00", "17:00"], ["22:20", "23:45"], ["00:15", "01:15"], ["03:00", "04:30"]]


def _extra_windows():
    q = config.load().get("queue") or {}
    return [] if not q.get("extra_slot") else (q.get("extra_windows") or EXTRA_DEFAULT)


def extra_time(day, now=None):
    """One random-looking but stable (same date -> same answer) time for the day's extra post, or None. Slots already past are skipped."""
    import random
    opts = _extra_windows()
    if not opts:
        return None
    rng = random.Random(day.toordinal() * 7919)
    tz = scheduler._tz()
    order = list(opts)
    rng.shuffle(order)
    busy = []
    for w in _windows().get(scheduler.DAYS[day.weekday()]) or []:
        (h1, m1), (h2, m2) = ((int(x) for x in t.split(":")) for t in w[:2])
        busy.append((h1 * 60 + m1, h2 * 60 + m2))
    for start, end in order:
        (h1, m1), (h2, m2) = ((int(x) for x in t.split(":")) for t in (start, end))
        a, b = h1 * 60 + m1, h2 * 60 + m2
        minute = rng.randint(a + 3, max(a + 3, b - 3))
        if minute % 5 == 0:
            minute += 1                                                 # never exactly :00 / :05 ...
        if any(wa - 40 <= minute <= wb + 40 for wa, wb in busy):        # not next to one of that weekday's regular windows
            continue
        t = datetime.datetime(day.year, day.month, day.day, minute // 60 % 24, minute % 60, tzinfo=tz)
        if now is None or t.astimezone(scheduler.UTC) > now + datetime.timedelta(minutes=LOCK_MIN + 5):
            return t
    return None


def day_times(day, n, now=None):
    """Local tz-aware posting times for `day` with n posts: n-1 inside that weekday's windows plus (when queue.extra_slot is on) one
    random extra post outside them."""
    key = scheduler.DAYS[day.weekday()]
    extra = extra_time(day, now) if n >= 2 else None
    regular = n - 1 if extra else n
    times = scheduler.window_times(day, {key: split_count(_windows().get(key) or [], regular)})
    return sorted(times + ([extra] if extra else []))


def _locked(i, now):
    if i["status"] == "held":
        return False
    return i["status"] == "posting" or (i["status"] in ("scheduled", "uploaded")
                                        and scheduler._parse(i["at"]) <= now + datetime.timedelta(minutes=LOCK_MIN))


def approved(now=None):
    """Clips waiting to go out: approved (or already in the queue for the future), not posted, in YOUR order."""
    now = now or scheduler._now()
    its = scheduler._load()
    active = {i["cid"]: i for i in its if i["status"] in scheduler.ACTIVE + ("held",)}
    out = []
    for m in store.all_clips():
        q = active.get(m["id"])
        # an upload marks the clip "posted", but one waiting on YouTube (scheduled, or held = private with no go-live time)
        # can still be placed
        if m.get("status") == "posted" and not (q and (q["status"] == "held" or
                                                         (q["status"] == "uploaded" and scheduler._parse(q["at"]) > now))):
            continue
        if not (m.get("approved") or (q and q["status"] != "held")):      # held + un-approved = you dropped it
            continue
        out.append({"id": m["id"], "title": m.get("title") or "", "origin": m.get("origin") or "clipforge",
                    "thumb": f"/api/thumb/{m['id']}?v={m.get('thumb_v', 0)}",
                    "generated": bool(m.get("generated")), "duration": m.get("duration"), "created": m.get("created") or "",
                    "source": (m.get("source") or {}).get("title") or "", "queue": q and {"id": q["id"], "at": q["at"], "status": q["status"]},
                    "locked": bool(q and _locked(q, now))})
    order = {cid: k for k, cid in enumerate(_load()["order"])}
    # your order first; clips you have not placed yet go after them, earliest scheduled / oldest first
    out.sort(key=lambda c: (order.get(c["id"], 10 ** 6), c["queue"]["at"] if c["queue"] else "9999", c["created"]))
    return out


def set_order(ids):
    with _lock:
        d = _load()
        d["order"] = [str(x) for x in ids]
        _save(d)
    return d["order"]


def set_day(date, count):
    datetime.date.fromisoformat(date)
    count = int(count)
    if not DAY_MIN <= count <= DAY_MAX:
        raise ValueError(f"posts per day must be {DAY_MIN}-{DAY_MAX}")
    with _lock:
        d = _load()
        d["days"][date] = count
        _save(d)
    return d["days"]


def days(n=14, now=None):
    """The next n days (today first) with their post count (yours, or the windows' normal count) and posting times."""
    now = now or scheduler._now()
    tz = scheduler._tz()
    today = now.astimezone(tz).date()
    saved = _load()["days"]
    out = []
    for k in range(n):
        day = today + datetime.timedelta(days=k)
        cnt = saved.get(day.isoformat(), default_count(day))
        out.append({"date": day.isoformat(), "weekday": day.strftime("%A"), "count": cnt, "default": default_count(day),
                    "custom": day.isoformat() in saved,
                    "times": [t.isoformat() for t in day_times(day, cnt, now)]})
    return out


def plan(n_days=14, now=None):
    """Pair the clips (in order) with the free future slots. Returns {"rows": [...], "unplaced": [...], "free": n}."""
    now = now or scheduler._now()
    its = scheduler._load()
    clips = approved(now)
    movable = [c for c in clips if not c["locked"]]
    locked_at = [scheduler._parse(i["at"]) for i in its if i["status"] in scheduler.ACTIVE and _locked(i, now)]
    slots = []
    for d in days(n_days, now):
        for t in d["times"]:
            s = datetime.datetime.fromisoformat(t).astimezone(scheduler.UTC)
            if s <= now + datetime.timedelta(minutes=LOCK_MIN):
                continue
            if any(abs((s - x).total_seconds()) < 600 for x in locked_at):
                continue                                            # a post that is about to go out keeps its place
            slots.append(s)
    slots.sort()
    rows = []
    for c, s in zip(movable, slots):
        old = c["queue"]["at"] if c["queue"] and c["queue"]["status"] != "held" else None
        if c["queue"] and c["queue"]["status"] == "held":            # private on YouTube, no time yet: gets this time there
            rows.append({**c, "to": scheduler._iso(s), "from": None, "change": "move"})
            continue
        rows.append({**c, "to": scheduler._iso(s), "from": old,
                     "change": "new" if not old else ("same" if old == scheduler._iso(s) else "move")})
    unplaced = movable[len(slots):]
    return {"rows": rows, "unplaced": unplaced, "free": max(0, len(slots) - len(movable)),
            "locked": [c for c in clips if c["locked"]]}


def apply(n_days=14):
    """Write the plan into the queue. Moves first (so nothing is double-booked), then adds the new ones."""
    p = plan(n_days)
    done, errors = 0, []
    for r in p["rows"]:
        if r["change"] != "move":
            continue
        try:
            q = r["queue"]
            st = q["status"]
            if st in ("uploaded", "held"):
                vid = store.load(r["id"]).get("youtube_id")
                if vid:
                    youtube.set_publish_at(vid, r["to"])           # it is already on YouTube: change its go-live time there
                st = "uploaded"
            scheduler._set(q["id"], at=r["to"], status=st, next_attempt_at=scheduler._iso(scheduler._now()))
            done += 1
        except Exception as e:
            errors.append({"clip": r["id"], "error": str(e)[:200]})
    for r in p["rows"]:
        if r["change"] != "new":
            continue
        try:
            if not store.load(r["id"]).get("approved"):
                store.update(r["id"], approved=True)
            scheduler.schedule(r["id"], r["to"])
            done += 1
        except Exception as e:
            errors.append({"clip": r["id"], "error": str(e)[:200]})
    # clips that no longer fit in the plan's days: take them back out of the waiting queue (uploaded ones keep their time)
    for c in p["unplaced"]:
        q = c["queue"]
        if q and q["status"] == "scheduled":
            scheduler._set(q["id"], status="cancelled")
    return {"changed": done, "errors": errors, "unplaced": len(p["unplaced"]),
            "kept_on_youtube": sum(1 for c in p["unplaced"] if c["queue"] and c["queue"]["status"] == "uploaded")}


def unapprove(cid):
    """✕ on a clip: it leaves the Approved list and every schedule. A queued one leaves the queue; one already uploaded to
    YouTube loses its go-live time there and stays private (not deleted; approve it again later to plan it)."""
    store.update(cid, approved=False)
    for i in scheduler._load():
        if i["cid"] != cid or i["status"] not in ("scheduled", "uploaded", "held"):
            continue
        if i["status"] == "uploaded":
            vid = store.load(cid).get("youtube_id")
            if vid:
                youtube.set_publish_at(vid, None)
            scheduler._set(i["id"], status="held")
        elif i["status"] == "scheduled":
            scheduler._set(i["id"], status="cancelled")
    with _lock:
        d = _load()
        if cid in d["order"]:
            d["order"].remove(cid)
            _save(d)
    return store.load(cid)


def hold_all(now=None):
    """Take every waiting post off the schedule but keep the clips approved (they stay in the Approved tab, in your order):
    queued ones leave the queue; ones already uploaded to YouTube lose their go-live time there and stay private (not deleted,
    no upload quota spent again later). Posts going out within LOCK_MIN minutes are left alone."""
    now = now or scheduler._now()
    held, unqueued, left, errors = 0, 0, 0, []
    for i in scheduler._load():
        if i["status"] not in ("scheduled", "uploaded"):
            continue
        if _locked(i, now):
            left += 1
            continue
        try:
            store.update(i["cid"], approved=True)
            if i["status"] == "uploaded":
                vid = store.load(i["cid"]).get("youtube_id")
                if vid:
                    youtube.set_publish_at(vid, None)
                scheduler._set(i["id"], status="held")
                held += 1
            else:
                scheduler._set(i["id"], status="cancelled")
                unqueued += 1
        except Exception as e:
            errors.append({"clip": i["cid"], "error": str(e)[:200]})
    return {"held_on_youtube": held, "unqueued": unqueued, "left_about_to_post": left, "errors": errors}


# ---- clipops clips -> ClipForge ----------------------------------------------------------------------------------------
def _clipops(path, timeout=120):
    with urllib.request.urlopen(CLIPOPS + path, timeout=timeout) as r:
        return json.load(r)


def imported():
    return {m["origin"]: m["id"] for m in store.all_clips() if str(m.get("origin", "")).startswith("clipops:")}


def import_clipops(write_metadata=True):
    """Copy every clip approved in clipops into ClipForge as an approved clip (once; the clipops clip is left as it is).
    ClipForge then writes its own title, description, tags and cover for it in the background."""
    have = imported()
    new, skipped = [], []
    for c in _clipops("/api/candidates"):
        if c.get("status") != "approved":
            continue
        key = f"clipops:{c['id']}"
        if key in have:
            continue
        src = Path(c.get("clip_path") or "")
        if not src.exists():
            skipped.append({"id": c["id"], "reason": "clip file not found"})
            continue
        cid = f"{datetime.datetime.now():%Y%m%d-%H%M}_clipops-{c['id']}"
        d = store.folder(cid)
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, d / "clip.mp4")
        dur = round(float(c.get("end") or 0) - float(c.get("start") or 0), 2)
        subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(max(0.0, dur * 0.4)), "-i", str(d / "clip.mp4"),
                        "-frames:v", "1", "-vf", "scale=360:-2", str(d / "clip.jpg")])
        st = c.get("source_title") or ""
        source = {"title": st, "channel": "", "url": ""}
        if "gta" in (st + " " + (c.get("title") or "")).lower():
            source["game"] = "GTA 6"
        store.save(cid, {"id": cid, "title": (c.get("title") or st or "GTA 6 clip")[:100], "description": "", "tags": [],
                         "thumb_text": "", "origin": key, "source": source, "source_file": None, "transcript": c.get("transcript") or "",
                         "start": 0, "end": dur, "duration": dur, "peak": dur * 0.4, "score": round(float(c.get("score") or 0) / 100, 3),
                         "status": "new", "approved": True, "generated": False, "mode": "shorts", "ai": None, "stream": "clipops",
                         "created": datetime.datetime.now().isoformat(timespec="seconds")})
        new.append(cid)
        time.sleep(1.1)                         # ids are per minute + clipops id, but keep folder times distinct anyway
    if new and write_metadata:
        threading.Thread(target=_write_all, args=(new,), daemon=True).start()
    return {"imported": new, "skipped": skipped, "already": len(have)}


def _write_all(cids):
    from . import generate
    for cid in cids:
        for attempt in range(3):
            try:
                generate.generate_all(cid, force_title=True)
                break
            except Exception as e:
                print("clipops import: title retry", cid, str(e)[:100])
                time.sleep(20)
