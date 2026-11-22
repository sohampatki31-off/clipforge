"""Dashboard API for the research subsystem, mounted by server.py as one router (/api/research...)."""
import threading
from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
import clipforge.research as research
from . import cache, feedback, playbook, quota, report, schedule

router = APIRouter(prefix="/api/research")
PAID = ("own_refresh", "daily", "weekly", "gaming")


def status():
    c = research.cfg()
    d = research.DIR
    led = quota.Ledger()
    pb, src = playbook.load()
    an = cache.read_json(d / "analysis.json")
    st = cache.read_json(d / "own_clips.json", {})
    fb = feedback.analyze(st, c)
    own = sum(1 for _ in st)
    return {
        "enabled": c["enabled"], "scheduled": bool(c.get("scheduled")), "auto_playbook": bool(c.get("auto_playbook")),
        "metadata_writer": bool(c["metadata_writer"]), "block_on_failure": bool(c["block_on_failure"]),
        "running": schedule.running(),
        "quota": {"day": quota.pacific_day(), "today": led.today(), "limits": led.limits(c), "remaining": led.remaining(c),
                  "search_unit_cost": c["search_unit_cost"]},
        "playbook": {"version": playbook.version(pb), "source": src, "confidence": pb["confidence"], "sample": pb["sample"],
                     "title_formulas": [r["text"] for r in pb["title_formulas"]], "hashtag_candidates": pb["hashtag_candidates"],
                     "bans": len(pb["metadata_bans"]), "own_feedback": pb.get("own_feedback")},
        "analysis": None if not an else {"analyzed_at": an.get("analyzed_at"), "sample": an["sample"], "confidence": an["confidence"]},
        "data": {"videos": len(cache.read_json(d / "videos.json", {})), "channels": len(cache.read_json(d / "channels.json", {})),
                 "scored": len(cache.read_json(d / "scores.json", {}))},
        "feedback": {"tracked": fb["tracked_clips"], "measured": fb["measured_clips"], "min_clips": fb["min_clips"],
                     "horizon": fb["horizon"], "proposals": fb["proposals"], "arms": fb["arms"]},
        "jobs": {j: {"estimate": schedule.estimate(j, c, own), "last": schedule.state().get(j)} for j in schedule.JOBS},
        "report": report.report_path(c).exists(),
    }


@router.get("")
def get_status():
    return status()


@router.get("/report", response_class=PlainTextResponse)
def get_report():
    p = report.report_path()
    if not p.exists():
        raise HTTPException(404, "no report yet: run the analysis first")
    return p.read_text(encoding="utf-8")


@router.post("/run")
def run(job: str, dry_run: bool = False, confirm: bool = False):
    """dry_run plans without any API call. Jobs that spend YouTube quota need confirm=true (the dashboard asks the owner first)."""
    if job not in schedule.JOBS:
        raise HTTPException(400, f"unknown job {job}")
    if dry_run or job == "analyze":
        out = schedule.run_job(job, dry_run=dry_run)
        if "error" in out:
            raise HTTPException(409, out["error"])
        return out
    if job in PAID and not confirm:
        raise HTTPException(400, f"{job} spends YouTube quota ({schedule.estimate(job)}); resend with confirm=true")
    if schedule.running():
        raise HTTPException(409, f"another research job is running ({schedule.running()})")
    threading.Thread(target=schedule.run_job, args=(job,), daemon=True).start()
    return {"started": job}
