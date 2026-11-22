"""Merged review hub: ClipForge's clips and clipops' clips in one list, approved from one page (/hub).
Nothing is copied: each tool keeps its own clips and its own approval state, so approving here shows up on that tool's own site
and vice versa. ClipForge approvals go straight into the posting windows (scheduler.autofill); clipops approvals set its
"approved" status (its own scheduler/publisher then handles them). Nothing here posts anything by itself."""
import json, urllib.error, urllib.request
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pathlib import Path
from pydantic import BaseModel

router = APIRouter(prefix="/api/hub")
CLIPOPS = "http://localhost:8765"
CLIPFORGE = "http://localhost:8800"
ACTIVE = ("scheduled", "posting", "uploaded")


def _http(base, path, body=None, timeout=20, method=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method=method or ("POST" if body is not None else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _clipops(path, body=None):
    return _http(CLIPOPS, path, body)


def _cf_items():
    d = _http(CLIPFORGE, "/api/state")
    queued = {q["cid"]: q for q in (d.get("queue") or {}).get("items", []) if q.get("status") in ACTIVE}
    out = []
    for m in d["clips"]:
        status = "posted" if m.get("status") == "posted" else "approved" if m.get("approved") else "review"
        src = m.get("source") or {}
        q = queued.get(m["id"])
        out.append({
            "key": "clipforge:" + m["id"], "tool": "clipforge", "id": m["id"], "title": m.get("title") or "", "status": status,
            "description": (m.get("description") or "")[:400], "duration": round(m.get("duration") or 0),
            "score": round(float(m.get("score") or 0) * 100), "source": src.get("title") or "", "channel": src.get("channel") or "",
            "hook": m.get("thumb_text") or "", "created": m.get("created") or "",
            "scheduled_at": q["at"] if q else None, "queue_status": q["status"] if q else None,
            "video": f"{CLIPFORGE}/media/{m['id']}/clip.mp4",
            "thumb": f"{CLIPFORGE}/media/{m['id']}/{'thumbnail.jpg?v=' + str(m.get('thumb_v', 0)) if m.get('thumbnail') else 'clip.jpg'}",
            "youtube_url": m.get("youtube_url"), "instagram_url": m.get("instagram_url"),
            "hashtags": m.get("hashtags") or [], "has_captions": m.get("captions", True), "native": CLIPFORGE + "/"})
    return out


def _co_items():
    out = []
    for c in _clipops("/api/candidates"):
        st = c.get("status") or "pending"
        out.append({
            "key": f"clipops:{c['id']}", "tool": "clipops", "id": c["id"], "title": c.get("title") or "",
            "status": {"pending": "review"}.get(st, st), "description": (c.get("description") or "")[:400],
            "duration": round((c.get("end") or 0) - (c.get("start") or 0)), "score": round(float(c.get("score") or 0)),
            "source": c.get("source_title") or "", "channel": "", "hook": c.get("ai_hook") or c.get("hook") or "",
            "created": c.get("created_at") or "", "scheduled_at": None, "queue_status": None,
            "video": CLIPOPS + (c.get("media_url") or ""), "thumb": None, "youtube_url": None, "instagram_url": None,
            "hashtags": c.get("hashtags") or [], "has_captions": bool(c.get("has_words")), "native": CLIPOPS + "/"})
    return out


@router.get("/clips")
def clips():
    items, errors = [], {}
    for name, fn in (("clipforge", _cf_items), ("clipops", _co_items)):
        try:
            items += fn()
        except Exception as e:                       # one tool being down must not hide the other one's clips
            errors[name] = str(e)[:120]
    order = {"review": 0, "approved": 1, "posted": 2, "rejected": 3}
    items.sort(key=lambda x: (order.get(x["status"], 4), -x["score"]))
    counts = {}
    for x in items:
        counts.setdefault(x["tool"], {}).setdefault(x["status"], 0)
        counts[x["tool"]][x["status"]] += 1
    return {"items": items, "counts": counts, "errors": errors}


class Pick(BaseModel):
    tool: str
    id: str | int


class ApproveIn(BaseModel):
    items: list[Pick]
    action: str = "approve"          # approve | unapprove | reject (clipops only)


@router.post("/approve")
def approve(b: ApproveIn):
    if b.action not in ("approve", "unapprove", "reject"):
        raise HTTPException(400, "action must be approve, unapprove or reject")
    results = []
    for p in b.items:
        try:
            if p.tool == "clipforge":
                if b.action == "reject":
                    raise ValueError("ClipForge has no reject: leave it or un-approve it")
                m = _http(CLIPFORGE, f"/api/clips/{p.id}/approve?value={'true' if b.action == 'approve' else 'false'}", {})
            elif p.tool == "clipops":
                status = {"approve": "approved", "unapprove": "pending", "reject": "rejected"}[b.action]
                _clipops(f"/api/candidates/{int(p.id)}/status", {"status": status})
            else:
                raise ValueError("unknown tool")
            results.append({"tool": p.tool, "id": p.id, "ok": True})
        except Exception as e:
            results.append({"tool": p.tool, "id": p.id, "ok": False, "error": str(e)[:150]})
    created = sum(1 for p, r in zip(b.items, results) if r["ok"] and p.tool == "clipforge" and b.action == "approve")
    return {"results": results, "scheduled": {"created": created} if created else None}


_proc = None


def _port():
    from . import config
    return int((config.load().get("hub") or {}).get("port", 8810))


def _port_open(port):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _stop():
    if _proc and _proc.poll() is None:
        _proc.terminate()


def start():
    """Launch the hub next to ClipForge unless it is already running or hub.autostart is false in config.yaml."""
    import atexit, subprocess, sys
    from . import config
    global _proc
    h = config.load().get("hub") or {}
    port = _port()
    if not h.get("autostart", True) or _port_open(port):
        return False
    log = open(config.DATA / "hub.log", "ab")
    _proc = subprocess.Popen([sys.executable, "-m", "clipforge.hub"], cwd=str(config.ROOT), stdout=log, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    atexit.register(_stop)
    return True


def make_app():
    app = FastAPI(title="Review hub")
    app.include_router(router)

    @app.get("/")
    @app.get("/hub")
    def page():
        return FileResponse(Path(__file__).parent / "web" / "hub.html")
    return app


app = make_app()

if __name__ == "__main__":          # python -m clipforge.hub   ->  http://localhost:8810
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=_port())
