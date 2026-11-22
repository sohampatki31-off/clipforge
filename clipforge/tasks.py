"""Background AI jobs for one clip (rewrite from the owner's note, new cover), so the website never waits on them and can show
their progress anywhere: on the clip's card, in the Approved list, in a header badge, in the clip window.
Each job reports real stages; the percentage inside a stage moves with time against how long that stage usually takes (the
image model gives no progress of its own), and jumps to 100 when the job finishes. Kept in memory: a restart forgets them."""
import math, threading, time, traceback

# stage -> (label, start %, end %, typical seconds)
STAGES = {
    "queued": ("Waiting to start", 0, 2, 2),
    "write": ("Writing title & description", 2, 25, 6),
    "plan": ("Planning the picture from your note", 25, 35, 6),
    "scene": ("Planning the picture", 25, 35, 6),
    "draw": ("Drawing the image (free image model, 30-90 s)", 35, 92, 50),
    "text": ("Adding the headline", 92, 99, 2),
}
DONE_KEEP = 180            # seconds a finished / failed job stays visible
_jobs = {}                 # cid -> job
_lock = threading.Lock()


def _pct(j, now):
    if j["state"] == "done":
        return 100
    label, a, b, typical = STAGES.get(j["stage"], STAGES["queued"])
    t = now - j["stage_at"]
    return round(a + (b - a) * (1 - math.exp(-t / max(1, typical))), 1)


def view(now=None):
    """{cid: {kind, state, stage, label, pct, seconds, error}} for the website; old finished jobs are dropped."""
    now = now or time.time()
    out = {}
    with _lock:
        for cid, j in list(_jobs.items()):
            if j["state"] != "running" and now - j["ended"] > DONE_KEEP:
                del _jobs[cid]
                continue
            out[cid] = {"kind": j["kind"], "state": j["state"], "stage": j["stage"],
                        "label": "Done" if j["state"] == "done" else ("Failed" if j["state"] == "error" else STAGES.get(j["stage"], STAGES["queued"])[0]),
                        "pct": _pct(j, now), "seconds": round((j["ended"] or now) - j["started"]), "error": j["error"],
                        "summary": j.get("summary")}
    return out


def busy(cid):
    with _lock:
        j = _jobs.get(cid)
        return bool(j and j["state"] == "running")


def start(cid, kind, fn):
    """Run fn(progress) in the background for this clip; one job per clip at a time. fn returns an optional summary string."""
    with _lock:
        if cid in _jobs and _jobs[cid]["state"] == "running":
            raise ValueError("this clip already has a job running - wait for it to finish")
        j = _jobs[cid] = {"kind": kind, "state": "running", "stage": "queued", "started": time.time(), "stage_at": time.time(),
                          "ended": 0, "error": None, "summary": None}

    def progress(stage):
        j["stage"], j["stage_at"] = stage, time.time()

    def run():
        try:
            j["summary"] = fn(progress)
            j["state"] = "done"
        except Exception as e:
            print("clip job failed:", cid, traceback.format_exc()[-400:])
            j["state"], j["error"] = "error", str(e)[:300]
        j["ended"] = time.time()
    threading.Thread(target=run, daemon=True).start()
    return view()[cid]
