"""Research jobs and the optional background scheduler. OFF by default (research.scheduled: false); the jobs can also be run
by hand from the dashboard or the CLI. Nothing here posts, edits or deletes anything on YouTube/Instagram, and the playbook is
only rebuilt automatically if research.auto_playbook is true."""
import datetime, math, threading, time
import clipforge.research as research
from . import cache, collector, feedback, gaming, patterns, playbook, quota, query_packs, report, scoring, youtube_client

JOBS = ("own_refresh", "daily", "weekly", "gaming", "analyze")
_lock = threading.Lock()
_running = {"job": None}


def _state_path():
    return research.DIR / "schedule_state.json"


def state():
    return cache.read_json(_state_path(), {})


def running():
    return _running["job"]


def _mark(job, ok, summary=None, error=None, now=None):
    with cache.locked(_state_path()):
        st = cache.read_json(_state_path(), {})
        st[job] = {"at": (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": ok,
                   "error": error, "summary": summary}
        cache.write_json(_state_path(), st)


def estimate(job, c=None, own_clips=0):
    """Worst-case API cost of a job: search calls and units (conservative search cost)."""
    c = c or research.cfg()
    cost = quota.unit_cost("search", c)
    if job == "own_refresh":
        calls = max(1, math.ceil(own_clips / 50)) if own_clips else 1
        return {"search_calls": 0, "units": calls}
    if job == "analyze":
        return {"search_calls": 0, "units": 0}
    s = (int(c["daily_queries"]) if job == "daily" else
         len(query_packs.GAMING_QUERIES) if job == "gaming" else int(c["max_search_calls_per_run"]))
    detail = int(c["max_video_detail_calls_per_run"]) + int(c["max_channel_detail_calls_per_run"])
    return {"search_calls": s, "units": s * cost + detail}


def due(st, now, c=None):
    """Which scheduled jobs should run now. `now` is aware; day/hour decisions use the computer's local time."""
    c = c or research.cfg()
    if not c.get("scheduled"):
        return []
    loc = now.astimezone()
    out = []
    last = lambda j: (datetime.datetime.fromisoformat(st[j]["at"].replace("Z", "+00:00")) if j in st else None)
    lo = last("own_refresh")
    if lo is None or (now - lo).total_seconds() >= 60 * float(c.get("own_refresh_minutes", 60)):
        out.append("own_refresh")
    same_day = lambda j: last(j) is not None and last(j).astimezone().date() == loc.date()
    same_week = lambda j: last(j) is not None and last(j).astimezone().isocalendar()[:2] == loc.isocalendar()[:2]
    if loc.weekday() == int(c.get("weekly_weekday", 6)) and loc.hour >= int(c.get("weekly_hour", 4)) and not same_week("weekly"):
        out.append("weekly")
    elif loc.hour >= int(c.get("daily_hour", 3)) and not same_day("daily") and not same_day("weekly"):
        out.append("daily")
    if (c.get("gaming_scheduled") and loc.weekday() == int(c.get("gaming_weekday", 2))
            and loc.hour >= int(c.get("gaming_hour", 5)) and not same_week("gaming")):
        out.append("gaming")                      # general-gaming pack, once a week (off unless research.gaming_scheduled)
    return out


def run_job(job, dry_run=False, now=None, service=None):
    """Run one job. Returns a summary dict (or {"error": ...}). One job at a time."""
    if job not in JOBS:
        return {"error": f"unknown job {job}"}
    c = research.cfg()
    if not c["enabled"]:
        return {"error": "research.enabled is false"}
    if not dry_run and job != "analyze" and service is None:
        from .. import youtube
        if not youtube.authed():
            return {"error": "YouTube is not connected"}
    if not _lock.acquire(blocking=False):
        return {"error": f"another research job is running ({_running['job']})"}
    _running["job"] = job
    try:
        client = youtube_client.Client(dry_run=dry_run, service=service)
        steps = {}
        if job == "own_refresh":
            steps["own_refresh"] = feedback.refresh(client, now=now)
        else:
            if job in ("daily", "weekly", "gaming"):
                steps["discover"] = collector.discover(client, job, now=now)
                steps["enrich"] = collector.enrich(client, 800, now=now)
            if not dry_run:
                steps["score"] = scoring.summarize(scoring.load_and_score(now))
                if job == "gaming":
                    steps["gaming_report"] = str(gaming.write())
                    _mark(job, True, steps, now=now)
                    return {"job": job, "dry_run": dry_run, "steps": steps}      # the GTA analysis/playbook is untouched
                an = patterns.run()
                steps["analyze"] = {"sample": an["sample"], "confidence": an["confidence"]}
                if c.get("scheduled_gemini") and job != "analyze":
                    steps["gemini"] = patterns.run_llm()
                steps["report"] = str(report.write() or "")
                if c.get("auto_playbook") and job != "analyze":
                    steps["playbook"] = playbook.build_from_disk()
        if not dry_run:
            _mark(job, True, steps, now=now)
        return {"job": job, "dry_run": dry_run, "steps": steps}
    except Exception as e:
        if not dry_run:
            _mark(job, False, error=f"{type(e).__name__}: {str(e)[:200]}", now=now)
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    finally:
        _running["job"] = None
        _lock.release()


def tick(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    ran = []
    for job in due(state(), now):
        run_job(job, now=now)
        ran.append(job)
    return ran


def loop(every=60):
    while True:
        try:
            tick()
        except Exception as e:
            print("research scheduler failed:", e)
        time.sleep(every)


def start():
    threading.Thread(target=loop, daemon=True).start()
