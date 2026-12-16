"""Shorts Uploader web app.  Run it with run.bat (Windows) or run.sh (Mac/Linux), then open http://localhost:8900"""
import re, threading, webbrowser
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
import core, youtube_api

PORT = 8900
app = FastAPI(title="Shorts Uploader")
_login = {"state": "idle", "error": ""}


class ScheduleIn(BaseModel):
    start_date: str
    times: list[str]
    tz: str
    ids: list[str] | None = None


def _fail(e, code=400):
    raise HTTPException(code, str(e))


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/state")
def state():
    core.scan()
    s = core.settings()
    return {"settings": s, "items": core.items(), "busy": core.is_busy(), "timezones": core.timezones(),
            "uploads_24h": len(core.uploads_last_24h()),
            "youtube": {"configured": youtube_api.configured(), "authed": youtube_api.authed(), "channel": youtube_api.channel_name(),
                        "login": _login["state"], "login_error": _login["error"]}}


@app.post("/api/settings")
def save_settings(d: dict):
    try:
        return core.save_settings(d)
    except (ValueError, TypeError) as e:
        _fail(e)


@app.post("/api/files")
async def add_file(request: Request, name: str):
    """Raw body upload: the page sends the chosen file as-is, so big videos never sit in memory and no extra package is needed."""
    safe = re.sub(r"[^\w.\- ]+", "_", Path(name).name).strip(" .")
    if Path(safe).suffix.lower() not in core.VIDEO_EXT:
        _fail("Choose a video file (.mp4, .mov, .m4v, .webm or .mkv).")
    dest = core.VIDEOS / safe
    n = 1
    while dest.exists():
        dest = core.VIDEOS / f"{Path(safe).stem}_{n}{Path(safe).suffix}"
        n += 1
    with open(dest, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    core.scan()
    return {"file": dest.name}


@app.post("/api/rescan")
def rescan():
    return {"added": core.scan()}


@app.patch("/api/items/{iid}")
def edit(iid: str, d: dict):
    try:
        return core.edit(iid, d)
    except KeyError as e:
        _fail(e, 404)
    except ValueError as e:
        _fail(e)


@app.delete("/api/items/{iid}")
def remove(iid: str, delete_file: bool = False):
    try:
        core.remove(iid, delete_file)
        return {"ok": True}
    except KeyError as e:
        _fail(e, 404)
    except ValueError as e:
        _fail(e)


@app.get("/api/items/{iid}/video")
def video(iid: str):
    try:
        return FileResponse(core.VIDEOS / core.get(iid)["file"])
    except KeyError as e:
        _fail(e, 404)


@app.post("/api/schedule")
def auto_schedule(d: ScheduleIn):
    try:
        return core.auto_schedule(d.start_date, d.times, d.tz, d.ids)
    except ValueError as e:
        _fail(e)


@app.post("/api/post")
def post(d: dict):
    """Upload the given ids (or every queued video) one after another in the background."""
    if not youtube_api.authed():
        _fail("Connect YouTube first (top of the page).")
    if core.is_busy():
        _fail("An upload is already running.")
    ids = d.get("ids") or [i["id"] for i in core.items() if i["status"] in ("queued", "error")]
    for iid in ids:                       # fail fast on a bad schedule instead of inside the background thread
        try:
            core.publish_at_for(core.get(iid))
        except (KeyError, ValueError) as e:
            _fail(e)
    threading.Thread(target=core.upload_many, args=(ids, youtube_api.upload_video), daemon=True).start()
    return {"started": len(ids)}


@app.post("/api/youtube/login")
def login():
    if not youtube_api.configured():
        _fail("secrets/client_secret.json is missing. Follow step 4 of START_HERE.md.")
    if _login["state"] == "waiting":
        return {"state": "waiting"}
    _login.update(state="waiting", error="")

    def run():
        try:
            youtube_api.login()
            _login.update(state="idle")
        except Exception as e:
            _login.update(state="error", error=str(e)[:300])
    threading.Thread(target=run, daemon=True).start()
    return {"state": "waiting"}


@app.post("/api/youtube/logout")
def logout():
    youtube_api.logout()
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT)
