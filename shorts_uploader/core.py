"""Shorts Uploader core: settings, time zones, the queue, and the upload flow. No web or Google imports here, so it is easy to test.

Everything the app stores lives next to this file:
  videos/          drop zone for the video files
  data/            settings.json, queue.json, uploads.json (created on first run)
  secrets/         client_secret.json and token.json (never shared)
"""
import json, re, shutil, subprocess, threading, uuid, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

HERE = Path(__file__).resolve().parent
VIDEOS = HERE / "videos"
DATA = HERE / "data"
SECRETS = HERE / "secrets"
for _d in (VIDEOS, DATA, SECRETS):
    _d.mkdir(parents=True, exist_ok=True)

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MIN_LEAD_MINUTES = 10          # YouTube needs a scheduled time a little in the future
MAX_SHORT_SECONDS = 180        # Shorts may be up to 3 minutes
DEFAULTS = {
    "timezone": "UTC",             # the time zone you type schedule times in
    "privacy": "public",           # used for "post now": public, unlisted or private
    "made_for_kids": False,
    "category_id": "22",           # 22 = People & Blogs, 24 = Entertainment, 20 = Gaming
    "add_shorts_tag": True,        # add #Shorts to the description when it is missing
    "description_footer": "",      # added under every description (links, credits)
    "default_tags": [],
    "max_uploads_per_day": 6,      # API quota: ~1,600 units per upload of the default 10,000 a day
}
_lock = threading.RLock()


# ---------------------------------------------------------------- settings
def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def settings():
    s = {**DEFAULTS, **_read(DATA / "settings.json", {})}
    return s


def save_settings(new):
    s = settings()
    for k in DEFAULTS:
        if k in new:
            s[k] = new[k]
    if not valid_timezone(s["timezone"]):
        raise ValueError(f"Unknown time zone: {s['timezone']}")
    if s["privacy"] not in ("public", "unlisted", "private"):
        raise ValueError("privacy must be public, unlisted or private")
    s["max_uploads_per_day"] = max(1, int(s["max_uploads_per_day"]))
    s["default_tags"] = clean_tags(s["default_tags"])
    with _lock:
        _write(DATA / "settings.json", s)
    return s


# ---------------------------------------------------------------- time zones
def timezones():
    return sorted(available_timezones() | {"UTC"})


def valid_timezone(name):
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return False


def to_utc(date_str, time_str, tz):
    """'2026-12-20', '18:30', 'Asia/Kolkata' -> aware UTC datetime. Refuses a clock time that does not exist (spring-forward gap)."""
    if not valid_timezone(tz):
        raise ValueError(f"Unknown time zone: {tz}")
    try:
        naive = dt.datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("Use a date like 2026-12-20 and a time like 18:30")
    local = naive.replace(tzinfo=ZoneInfo(tz))
    back = local.astimezone(dt.timezone.utc).astimezone(ZoneInfo(tz)).replace(tzinfo=None)
    if back != naive:
        raise ValueError(f"{time_str} on {date_str} does not exist in {tz} (clocks change that day). Pick another time.")
    return local.astimezone(dt.timezone.utc)


def rfc3339(utc_dt):
    return utc_dt.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def check_future(utc_dt, now=None):
    now = now or now_utc()
    if utc_dt < now + dt.timedelta(minutes=MIN_LEAD_MINUTES):
        raise ValueError(f"The time must be at least {MIN_LEAD_MINUTES} minutes from now (in the time zone you chose).")


def daily_slots(start_date, times, count, tz, now=None):
    """The next `count` slots at the given clock times each day, starting at start_date, skipping any that are already past.
    Wall-clock times stay the same across daylight saving. Returns [(date_str, time_str), ...]."""
    now = now or now_utc()
    times = sorted({t.strip() for t in times if t.strip()})
    if not times:
        raise ValueError("Give at least one time of day, like 09:00")
    day = dt.datetime.strptime(start_date, "%Y-%m-%d").date()
    out = []
    for _ in range(800):
        for t in times:
            try:
                u = to_utc(day.isoformat(), t, tz)
            except ValueError as e:
                if "does not exist" in str(e):
                    continue
                raise
            if u >= now + dt.timedelta(minutes=MIN_LEAD_MINUTES):
                out.append((day.isoformat(), t))
                if len(out) == count:
                    return out
        day += dt.timedelta(days=1)
    return out


# ---------------------------------------------------------------- text
def clean_tags(tags):
    if isinstance(tags, str):
        tags = re.split(r"[,\n]", tags)
    seen, out, total = set(), [], 0
    for t in tags or []:
        t = str(t).strip().lstrip("#").replace("<", "").replace(">", "")
        if not t or t.lower() in seen:
            continue
        if total + len(t) + 1 > 480:           # YouTube allows ~500 characters of tags in total
            break
        seen.add(t.lower())
        out.append(t)
        total += len(t) + 1
    return out


def build_body(item, s, publish_at=None):
    """The YouTube videos.insert request body for a queue item."""
    title = re.sub(r"[<>]", "", (item.get("title") or "").strip())[:100] or Path(item["file"]).stem[:100]
    desc = (item.get("description") or "").strip()
    if s.get("description_footer"):
        desc = (desc + "\n\n" + s["description_footer"].strip()).strip()
    if s.get("add_shorts_tag") and "#shorts" not in (title + desc).lower():
        desc = (desc + "\n\n#Shorts").strip()
    desc = re.sub(r"[<>]", "", desc)
    while len(desc.encode("utf-8")) > 4900:
        desc = desc[:-50]
    tags = clean_tags(list(item.get("tags") or []) + list(s.get("default_tags") or []))
    privacy = item.get("privacy") or s["privacy"]
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(s["made_for_kids"])}
    if publish_at:                                   # scheduled publishing needs private + a UTC time
        status.update(privacyStatus="private", publishAt=publish_at)
    return {"snippet": {"title": title, "description": desc, "tags": tags, "categoryId": str(s["category_id"])}, "status": status}


# ---------------------------------------------------------------- video inspection
def probe(path):
    """Length and shape of a video via ffprobe, if it is installed. Returns {} when it is not (warnings are optional)."""
    if not shutil.which("ffprobe"):
        return {}
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=30)
        j = json.loads(r.stdout)
        st = (j.get("streams") or [{}])[0]
        return {"width": st.get("width"), "height": st.get("height"), "seconds": float(j.get("format", {}).get("duration") or 0)}
    except Exception:
        return {}


def warnings_for(info):
    w = []
    if info.get("seconds", 0) > MAX_SHORT_SECONDS:
        w.append(f"Longer than 3 minutes ({int(info['seconds'])}s): YouTube will not treat it as a Short.")
    if info.get("width") and info.get("height") and info["width"] > info["height"]:
        w.append("Wide (landscape) video: YouTube only treats vertical or square videos as Shorts.")
    return w


# ---------------------------------------------------------------- queue
def _items():
    return _read(DATA / "queue.json", [])


def _save_items(items):
    _write(DATA / "queue.json", items)


def _title_from_name(name):
    t = re.sub(r"[_\-]+", " ", Path(name).stem).strip()
    return (t[:1].upper() + t[1:])[:100]


def scan():
    """Add every new video in videos/ to the queue. Returns the number of videos added."""
    with _lock:
        items = _items()
        known = {i["file"] for i in items}
        added = 0
        for f in sorted(VIDEOS.iterdir()):
            if f.suffix.lower() in VIDEO_EXT and f.name not in known and not f.name.startswith("."):
                items.append({"id": uuid.uuid4().hex[:8], "file": f.name, "title": _title_from_name(f.name), "description": "", "tags": [],
                              "privacy": None, "schedule": None, "status": "queued", "pct": 0, "warnings": warnings_for(probe(f)),
                              "added": now_utc().isoformat(timespec="seconds")})
                added += 1
        _save_items(items)
        return added


def items():
    return [i for i in _items() if i["status"] != "removed"]


def get(iid):
    for i in _items():
        if i["id"] == iid:
            return i
    raise KeyError("No such video in the queue")


def update(iid, **fields):
    with _lock:
        its = _items()
        for i in its:
            if i["id"] == iid:
                i.update(fields)
                _save_items(its)
                return i
    raise KeyError("No such video in the queue")


def edit(iid, d):
    """Apply an edit from the web page. `schedule` is None (post now) or {date, time, tz}; it is validated here."""
    i = get(iid)
    if i["status"] in ("uploading", "scheduled", "posted"):
        raise ValueError("This video is already uploaded; change it in YouTube Studio.")
    f = {}
    if "title" in d:
        f["title"] = str(d["title"])[:100]
    if "description" in d:
        f["description"] = str(d["description"])[:4900]
    if "tags" in d:
        f["tags"] = clean_tags(d["tags"])
    if "privacy" in d:
        if d["privacy"] not in (None, "", "public", "unlisted", "private"):
            raise ValueError("privacy must be public, unlisted or private")
        f["privacy"] = d["privacy"] or None
    if "schedule" in d:
        sc = d["schedule"]
        if not sc:
            f["schedule"] = None
        else:
            tz = sc.get("tz") or settings()["timezone"]
            check_future(to_utc(sc.get("date", ""), sc.get("time", ""), tz))
            f["schedule"] = {"date": sc["date"], "time": sc["time"], "tz": tz}
    if i["status"] == "error":
        f.update(status="queued", error=None)
    return update(iid, **f)


def remove(iid, delete_file=False):
    i = get(iid)
    if i["status"] == "uploading":
        raise ValueError("Wait for the upload to finish first.")
    if delete_file:
        (VIDEOS / i["file"]).unlink(missing_ok=True)
    update(iid, status="removed")


def auto_schedule(start_date, times, tz, ids=None, now=None):
    """Give the queued videos (in queue order) the next free daily slots. Returns the items that were scheduled."""
    todo = [i for i in items() if i["status"] in ("queued", "error") and (ids is None or i["id"] in ids)]
    slots = daily_slots(start_date, times, len(todo), tz, now)
    out = []
    for i, (d, t) in zip(todo, slots):
        out.append(update(i["id"], schedule={"date": d, "time": t, "tz": tz}, status="queued", error=None))
    return out


def publish_at_for(item):
    sc = item.get("schedule")
    if not sc:
        return None
    u = to_utc(sc["date"], sc["time"], sc["tz"])
    check_future(u)
    return rfc3339(u)


# ---------------------------------------------------------------- upload flow
def _times():
    return _read(DATA / "uploads.json", {}).get("times", [])


def uploads_last_24h(now=None):
    cut = (now or now_utc()) - dt.timedelta(hours=24)
    return [t for t in _times() if dt.datetime.fromisoformat(t) > cut]


def _log_upload():
    _write(DATA / "uploads.json", {"times": (_times() + [now_utc().isoformat(timespec="seconds")])[-200:]})


_busy = threading.Lock()


def is_busy():
    return _busy.locked()


def upload_one(iid, uploader):
    """Upload one queued video. `uploader(path, body, progress) -> response dict` does the real YouTube call (injected so tests can fake it)."""
    s = settings()
    i = get(iid)
    if i["status"] not in ("queued", "error"):
        raise RuntimeError(f"This video is {i['status']}, not waiting to be uploaded.")
    path = VIDEOS / i["file"]
    if not path.exists():
        raise RuntimeError(f"The file videos/{i['file']} is missing.")
    if len(uploads_last_24h()) >= s["max_uploads_per_day"]:
        raise RuntimeError(f"Daily upload limit reached ({s['max_uploads_per_day']}). Raise it in Settings if your YouTube quota allows.")
    publish_at = publish_at_for(i)                    # raises if the chosen time slipped into the past
    body = build_body(i, s, publish_at)
    update(iid, status="uploading", pct=0, error=None)
    try:
        resp = uploader(path, body, lambda p: update(iid, pct=int(p)))
    except Exception as e:
        update(iid, status="error", error=str(e)[:400])
        raise
    _log_upload()
    got = (resp.get("status") or {}).get("privacyStatus")
    note = None
    if got and got != body["status"]["privacyStatus"]:
        note = (f"YouTube made the video {got} although {body['status']['privacyStatus']} was requested. "
                "This happens until your Google API project passes the API compliance audit (see START_HERE.md, step 7).")
    return update(iid, status="scheduled" if publish_at else "posted", pct=100, youtube_id=resp["id"],
                  youtube_url=f"https://youtube.com/shorts/{resp['id']}", publish_at=publish_at, note=note,
                  uploaded_at=now_utc().isoformat(timespec="seconds"))


def upload_many(ids, uploader):
    """Upload the given items one after another; a failure stops that item but not the rest. Only one run at a time."""
    if not _busy.acquire(blocking=False):
        raise RuntimeError("An upload is already running.")
    try:
        for iid in ids:
            try:
                upload_one(iid, uploader)
            except Exception as e:
                print("upload failed:", iid, e)
    finally:
        _busy.release()
