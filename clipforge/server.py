"""ClipForge - web UI + API.  Run: ./run.sh  then open http://localhost:8800"""
import threading
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import usage, generate, config, pipeline, live, store, seo, youtube, poster, thumbnails, autopost, ai, scheduler, instagram, analytics, freellm, planner, tasks, cloudsync

WEB = Path(__file__).parent / "web"
app = FastAPI(title="ClipForge")
from .research import api as research_api, schedule as research_schedule      # research & metadata agent (own router)
app.include_router(research_api.router)
from . import hub                                  # merged review page for ClipForge + clipops clips (/hub)
app.include_router(hub.router)


class JobIn(BaseModel):
    url: str
    mode: str | None = None
    auto_upload: bool = False
    section: list[float] | None = None      # [start_s, end_s]: download only this part of a long stream
    captions: bool | None = None            # False = no burned-in captions (Hindi streams)


class LiveIn(BaseModel):
    url: str
    name: str = ""


class ClipEdit(BaseModel):
    title: str
    description: str
    tags: list[str]


@app.on_event("startup")
def _start():
    freellm.start()
    hub.start()                       # merged review page (port 8810) unless it is already running
    pipeline.start()
    live.start()
    autopost.start()
    scheduler.start()
    instagram.start_media()
    cloudsync.start()                  # idle unless instagram.cloud is true and secrets/cloud.env is filled in
    analytics.start()
    research_schedule.start()          # idle unless research.scheduled is true


class QueueIn(BaseModel):
    cid: str
    at: str
    privacy: str | None = None


@app.get("/")
def index():          # never cached: after an update the browser always gets the new page
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/hub")
def hub_page():
    return FileResponse(WEB / "hub.html")


@app.get("/api/thumb/{cid}")
def small_thumb(cid: str):
    """A 240 px wide copy of the clip's cover (or frame) for lists: the full covers are 1080x1920 and made the page load ~30 MB.
    Made once, remade when the cover changes; the browser may keep it (the URL carries the cover version)."""
    import subprocess
    d = store.folder(cid)
    src = d / "thumbnail.jpg" if (d / "thumbnail.jpg").exists() else d / "clip.jpg"
    if not src.exists():
        raise HTTPException(404)
    small = d / "thumb_s.jpg"
    if not small.exists() or small.stat().st_mtime < src.stat().st_mtime:
        subprocess.run([config.FFMPEG, "-y", "-v", "error", "-i", str(src), "-vf", "scale=240:-2", "-q:v", "4", str(small)])
    if not small.exists():
        return FileResponse(src)
    return FileResponse(small, headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/state")
def state():
    cfg = config.load()
    return {"jobs": [{k: v for k, v in j.items() if k != "opts"} for j in list(pipeline.JOBS.values())[-30:]][::-1],
            "live": [{**s, "state": live.status().get(s["url"], "idle")} for s in cfg["live"].get("streams", [])],
            "clips": store.all_clips(),
            "youtube": {"configured": youtube.configured(), "authed": youtube.authed(), "channel": youtube.channel_name(), "privacy": cfg["youtube"]["privacy"]},
            "autopost": {**autopost.status(), "enabled": cfg["autopost"]["enabled"], "max": cfg["autopost"]["max_per_window"], "hours": cfg["autopost"]["window_hours"]},
            "queue": {"items": scheduler.items(), "status": scheduler.status(), **scheduler._cfg()},
            "instagram": {**instagram.status(), "cloud": cloudsync.status()},
            "keys": {"gemini": bool(ai.key())},
            "tasks": tasks.view(),
            "budget": usage.summary(),
            "mode": cfg["clip"]["mode"], "folder": str(config.clips_dir())}


@app.post("/api/jobs")
def add_job(b: JobIn):
    sec = b.section if b.section and len(b.section) == 2 and b.section[1] > b.section[0] else None
    return pipeline.new_job("url", b.url.strip(), mode=b.mode, auto_upload=b.auto_upload, section=sec, captions=b.captions)["id"]


@app.post("/api/live")
def add_live(b: LiveIn):
    cfg = config.load()
    cfg["live"].setdefault("streams", []).append({"url": b.url.strip(), "name": b.name, "enabled": True})
    config.save(cfg)
    return "ok"


@app.post("/api/live/agent")
def live_agent(url: str, enabled: bool):
    cfg = config.load()
    for s in cfg["live"].get("streams", []):
        if s["url"] == url:
            s["star_agent"] = enabled
    config.save(cfg)
    return "ok"


@app.get("/api/usage")
def get_usage():
    return usage.summary()


@app.delete("/api/live")
def del_live(url: str):
    cfg = config.load()
    cfg["live"]["streams"] = [s for s in cfg["live"].get("streams", []) if s["url"] != url]
    config.save(cfg)
    return "ok"


@app.post("/api/settings/{key}")
def setting(key: str, value: str):
    cfg = config.load()
    if key == "mode" and value in ("shorts", "landscape"):
        cfg["clip"]["mode"] = value
    elif key == "privacy" and value in ("private", "unlisted", "public"):
        cfg["youtube"]["privacy"] = value
    elif key == "auto_upload":
        cfg["youtube"]["auto_upload"] = value == "true"
    else:
        raise HTTPException(400)
    config.save(cfg)
    return "ok"


@app.put("/api/clips/{cid}")
def edit(cid: str, b: ClipEdit):
    m = store.load(cid)
    m.update(title=b.title[:100], description=b.description, tags=b.tags)
    store.save(cid, m)
    return m


@app.post("/api/clips/{cid}/seo")
def regen(cid: str):
    m = store.load(cid)
    m.update(seo.generate({"transcript": m.get("transcript", ""), "duration": m["duration"], "source": m["source"]}))
    store.save(cid, m)
    return m


@app.post("/api/clips/{cid}/upload")
def upload(cid: str):
    if not youtube.authed():
        raise HTTPException(400, "Connect YouTube first")
    try:
        poster.post_async(cid)
    except Exception as e:
        raise HTTPException(409, str(e))
    return "started"


@app.post("/api/clips/{cid}/generate")
def gen(cid: str):
    try:
        return generate.generate_all(cid)
    except Exception as e:
        raise HTTPException(500, str(e))


class ThumbIn(BaseModel):
    prompt: str | None = None       # Gemini brief, or (AI cover mode) the scene the background should show
    headline: str | None = None     # AI cover mode: the headline text drawn on the cover


@app.post("/api/clips/{cid}/thumbnail")
def thumb(cid: str, b: ThumbIn | None = None):
    """Starts in the background and answers at once; progress shows in /api/state -> tasks."""
    prompt = (b.prompt.strip() or None) if b and b.prompt else None
    head = (b.headline.strip() or None) if b and b.headline else None

    def job(progress):
        thumbnails.make(cid, prompt, head, progress=progress)
        return _cover_summary(cid)
    try:
        return tasks.start(cid, "cover", job)
    except ValueError as e:
        raise HTTPException(409, str(e))


class PromptIn(BaseModel):
    text: str


@app.get("/api/prompts/thumbnail_director")
def get_director():
    mine = config.DATA / "prompts" / "thumbnail_director.md"
    return {"text": config.prompt("thumbnail_director"), "custom": mine.exists(), "has_placeholder": True}


@app.put("/api/prompts/thumbnail_director")
def put_director(b: PromptIn):
    if "{format_spec}" not in b.text:
        raise HTTPException(400, "Keep the {format_spec} placeholder - it is replaced by the portrait/landscape rules")
    (config.DATA / "prompts" / "thumbnail_director.md").write_text(b.text)
    return "saved"


@app.delete("/api/prompts/thumbnail_director")
def reset_director():
    (config.DATA / "prompts" / "thumbnail_director.md").unlink(missing_ok=True)
    return {"text": config.prompt("thumbnail_director")}


@app.post("/api/queue")
def queue_add(b: QueueIn):
    try:
        return scheduler.schedule(b.cid, b.at, b.privacy)
    except (ValueError, KeyError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/queue/auto")
def queue_auto(days: int = 14, per_day: int | None = None):
    return scheduler.autofill(days, per_day)


@app.delete("/api/queue/{qid}")
def queue_cancel(qid: str):
    scheduler.cancel(qid)
    return "ok"


@app.post("/api/queue/{qid}/retry")
def queue_retry(qid: str):
    scheduler.retry(qid)
    return "ok"


@app.post("/api/clips/{cid}/instagram")
def post_instagram(cid: str):
    if not instagram.configured():
        raise HTTPException(400, "Instagram is not set up yet (secrets/keys.env)")
    instagram.publish_async(cid)
    return "started"


@app.post("/api/clips/{cid}/unpost-instagram")
def unpost_instagram(cid: str):
    m = store.load(cid)
    for k in ("instagram_id", "instagram_url", "instagram_at", "ig_post"):
        m.pop(k, None)
    store.save(cid, m)
    return m


@app.get("/api/analytics")
def get_analytics(refresh: bool = False):
    return analytics.refresh(True) if refresh else analytics.get()


@app.post("/api/clips/{cid}/unpost")
def unpost(cid: str):
    """Mark a clip as not posted (e.g. the YouTube video was deleted) so it can be posted again."""
    m = store.load(cid)
    for k in ("youtube_id", "youtube_url", "uploaded_at", "thumb_error", "post"):
        m.pop(k, None)
    m.update(status="new")
    store.save(cid, m)
    return m


@app.post("/api/clips/{cid}/star")
def star(cid: str, value: bool = True):
    return store.update(cid, star=value, starred_by="user" if value else None)


@app.post("/api/clips/{cid}/approve")
def approve(cid: str, value: bool = True):
    if not value:                     # off every schedule, YouTube included (an uploaded video stays private, not deleted)
        try:
            return planner.unapprove(cid)
        except Exception as e:
            raise HTTPException(502, f"could not unschedule it on YouTube: {str(e)[:200]}")
    m = store.update(cid, approved=True)
    if not (config.load().get("queue") or {}).get("manual_plan", True):
        scheduler.autofill()          # old behaviour: straight into the next free slot
    return m                          # manual plan (default): approved clips wait in the Approved tab for your order


class RewriteIn(BaseModel):
    note: str
    text: bool = True
    cover: bool = True


def _cover_summary(cid):
    m = store.load(cid)
    if m.get("thumbnail_by") != "cover-ai":
        return f"no AI image model was free, so a video frame was used with headline “{m.get('thumb_text', '')}” - try again later"
    return f"new cover, headline “{m.get('thumb_text', '')}”"


@app.post("/api/clips/{cid}/rewrite")
def rewrite(cid: str, b: RewriteIn):
    """Starts in the background and answers at once; progress shows in /api/state -> tasks."""
    if not (b.note or "").strip():
        raise HTTPException(400, "write a note first: what happens in the clip / how you want the title or cover")

    def job(progress):
        before = store.load(cid)["title"]
        m = generate.rewrite(cid, b.note, b.text, b.cover, progress=progress)
        parts = []
        if b.text:
            parts.append(f"new title: “{m['title']}”" if m["title"] != before else "title kept (the model wrote the same one)")
        if b.cover:
            parts.append(_cover_summary(cid))
        return " · ".join(parts)
    try:
        return tasks.start(cid, "rewrite", job)
    except ValueError as e:
        raise HTTPException(409, str(e))


class OrderIn(BaseModel):
    ids: list[str]


class DayIn(BaseModel):
    date: str
    count: int


@app.get("/api/plan")
def plan_get(days: int = 14):
    return {"clips": planner.approved(), "days": planner.days(days), "plan": planner.plan(days), "tasks": tasks.view()}


@app.get("/api/tasks")
def tasks_get():
    return tasks.view()


@app.put("/api/plan/order")
def plan_order(b: OrderIn):
    return planner.set_order(b.ids)


@app.put("/api/plan/day")
def plan_day(b: DayIn):
    try:
        return planner.set_day(b.date, b.count)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/plan/apply")
def plan_apply(days: int = 14):
    r = planner.apply(days)
    cloudsync.sync_async()             # the cloud poster gets the new times right away
    return r


@app.post("/api/cloud/sync")
def cloud_sync():
    if not cloudsync.configured():
        raise HTTPException(400, "secrets/cloud.env is not filled in yet")
    return cloudsync.sync()


@app.get("/api/cloud/status")
def cloud_status():
    return cloudsync.status()


@app.post("/api/plan/hold")
def plan_hold():
    return planner.hold_all()


@app.post("/api/plan/import-clipops")
def plan_import():
    try:
        return planner.import_clipops()
    except Exception as e:
        raise HTTPException(502, f"clipops did not answer: {str(e)[:150]}")


@app.post("/api/clips/{cid}/privacy")
def clip_privacy(cid: str, value: str):
    if value not in ("private", "unlisted", "public"):
        raise HTTPException(400)
    return store.update(cid, privacy=value)


@app.post("/api/youtube/auth")
def yt_auth():
    if not youtube.configured():
        raise HTTPException(400, "Put your OAuth client JSON in secrets/client_secret.json first")
    threading.Thread(target=youtube.auth, daemon=True).start()
    return "Google sign-in opened in your browser"


@app.post("/api/youtube/logout")
def yt_logout():
    youtube.logout()
    return "ok"


@app.post("/api/autopost")
def autopost_toggle(enabled: bool):
    cfg = config.load()
    cfg["autopost"]["enabled"] = enabled
    config.save(cfg)
    return "ok"


@app.delete("/api/clips/{cid}")
def delete(cid: str):
    store.delete(cid)
    return "ok"


app.mount("/media", StaticFiles(directory=str(config.clips_dir())), name="media")
