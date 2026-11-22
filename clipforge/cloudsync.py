"""Cloud posting for Instagram: the Cloudflare Worker in cloudposter/ posts each Reel at its slot time, so this laptop can be off.

This module is ClipForge's side of it:
  * sync()  - uploads the video + cover of every clip that is waiting in the posting queue to the Worker's R2 bucket (only what is
              missing or changed), then sends the queue (clip id, slot time, caption). The Worker never posts the same clip twice.
  * pull()  - asks the Worker what it has posted / failed / skipped and records that on the clips and in the queue, so the website
              shows it and nothing else tries to post it again.
  * While cloud mode is on (config instagram.cloud: true AND secrets/cloud.env filled in) the local Instagram poster in
    scheduler._ig_tick stays silent - two posters would mean double posts.
secrets/cloud.env:   CLOUDPOSTER_URL=https://<your worker>.workers.dev      CLOUDPOSTER_TOKEN=<admin token>
A background loop syncs every 5 minutes while ClipForge runs; the Worker keeps posting on its own when ClipForge is closed.
"""
import datetime, json, os, threading, time, urllib.error, urllib.request
from . import config, scheduler, store, instagram

SYNC_EVERY = 300
LATE_H = 36                                   # same limit as the Worker: older slots are not queued
MAX_CLOUD_MB = 3000                           # never keep more than this in the bucket: R2's free allowance is 10 GB, this stays far below
_known = {}                                   # (clip id, file name) -> size we already saw in the bucket: saves a read request per file per sync
_state = {"at": None, "msg": "not synced yet", "queued": 0, "uploaded": 0, "posted": 0, "dry_run": None, "error": None}
_lock = threading.Lock()


def configured():
    return bool(os.environ.get("CLOUDPOSTER_URL") and os.environ.get("CLOUDPOSTER_TOKEN"))


def enabled():
    """Cloud mode: switched on in config AND the Worker's address + token are present."""
    return bool((config.load().get("instagram") or {}).get("cloud")) and configured()


def status():
    return {"enabled": enabled(), "configured": configured(), **_state}


def _req(method, path, data=None, headers=None, timeout=60):
    h = {"Authorization": "Bearer " + os.environ["CLOUDPOSTER_TOKEN"], "User-Agent": "clipforge-sync", **(headers or {})}
    return urllib.request.urlopen(urllib.request.Request(os.environ["CLOUDPOSTER_URL"].rstrip("/") + path, data=data, method=method, headers=h), timeout=timeout)


def _remote_size(cid, name, size=None):
    if size is not None and _known.get((cid, name)) == size:
        return size                                # confirmed earlier in this run of ClipForge: no request needed
    try:
        got = int(_req("HEAD", f"/admin/file/{cid}/{name}", timeout=30).headers.get("x-size", "-1"))
        if size is not None and got == size:
            _known[(cid, name)] = size
        return got
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _upload(cid, name, path):
    size = path.stat().st_size
    with open(path, "rb") as f:
        _req("PUT", f"/admin/file/{cid}/{name}", data=f, headers={"Content-Length": str(size)}, timeout=900)
    _known[(cid, name)] = size


def waiting():
    """Queue entries the Worker should post: slot not more than LATE_H hours ago, clip not on Instagram yet, files present."""
    now = scheduler._now()
    out = []
    for i in sorted(scheduler._load(), key=lambda x: x["at"]):
        if i["status"] not in ("scheduled", "uploaded", "posted") or i.get("ig") in ("posted", "failed", "missed"):
            continue
        if scheduler._parse(i["at"]) < now - datetime.timedelta(hours=LATE_H):
            continue
        try:
            m = store.load(i["cid"])
        except Exception:
            continue
        if m.get("instagram_id") or not (store.folder(i["cid"]) / "clip.mp4").exists():
            continue
        out.append({"id": i["cid"], "at": i["at"], "caption": instagram.caption(m), "has_cover": (store.folder(i["cid"]) / "thumbnail.jpg").exists(),
                    "queue_id": i["id"]})
    return out


def sync(max_uploads=None):
    """Upload what is missing, send the queue, read back the results. Safe to run again and again."""
    with _lock:
        res = {"uploaded": 0, "queued": 0, "errors": []}
        try:
            items = waiting()
            total_mb = sum((store.folder(it["id"]) / n).stat().st_size for it in items for n in ("clip.mp4", "thumbnail.jpg")
                           if (store.folder(it["id"]) / n).exists()) / 1e6
            if total_mb > MAX_CLOUD_MB:                # free-tier guard: refuse instead of risking a bill
                raise RuntimeError(f"{total_mb:.0f} MB is waiting, over the {MAX_CLOUD_MB} MB safety limit for the free bucket - nothing uploaded")
            for it in items:
                for name in ("clip.mp4", "thumbnail.jpg"):
                    p = store.folder(it["id"]) / name
                    if not p.exists():
                        continue
                    if max_uploads is not None and res["uploaded"] >= max_uploads:
                        break
                    if _remote_size(it["id"], name, p.stat().st_size) != p.stat().st_size:
                        _upload(it["id"], name, p)
                        res["uploaded"] += 1
            _req("PUT", "/admin/queue", data=json.dumps([{k: v for k, v in it.items() if k != "queue_id"} for it in items]).encode(),
                 headers={"Content-Type": "application/json"})
            res["queued"] = len(items)
            res.update(pull())
            _state.update(at=datetime.datetime.now().isoformat(timespec="seconds"), msg="ok", queued=res["queued"], uploaded=res["uploaded"],
                          posted=res.get("posted", 0), error=None)
        except Exception as e:
            res["errors"].append(str(e)[:200])
            _state.update(at=datetime.datetime.now().isoformat(timespec="seconds"), msg="sync failed", error=str(e)[:200])
        return res


def pull():
    """What the Worker has done so far: record posted / failed / missed on the clips and in the queue."""
    items = json.load(_req("GET", "/admin/queue"))
    st = json.load(_req("GET", "/admin/status"))
    _state["dry_run"] = st.get("dry_run")
    by_clip = {}
    for q in scheduler._load():
        by_clip.setdefault(q["cid"], []).append(q)
    posted = 0
    for it in items:
        if it["state"] not in ("posted", "failed", "missed"):
            continue
        dry = str(it.get("media_id", "")).startswith("dry-run")
        for q in by_clip.get(it["id"], []):
            if dry or q.get("ig") == it["state"]:
                continue
            scheduler._set(q["id"], ig=it["state"], ig_at=it.get("posted_at") or None, ig_error=it.get("error"))
        if it["state"] == "posted" and not dry:
            try:
                store.update(it["id"], instagram_id=it.get("media_id"), instagram_url=it.get("permalink"),
                             instagram_at=(it.get("posted_at") or "")[:19])
            except Exception:
                pass
        posted += it["state"] == "posted" and not dry
    return {"posted": posted, "cloud_state": st}


def sync_async():
    if enabled():
        threading.Thread(target=sync, daemon=True).start()


def loop():
    while True:
        try:
            if enabled():
                sync()
        except Exception as e:
            _state["error"] = str(e)[:200]
        time.sleep(SYNC_EVERY)


def start():
    threading.Thread(target=loop, daemon=True).start()
