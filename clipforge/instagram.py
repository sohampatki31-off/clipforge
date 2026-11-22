"""Instagram Reels publishing through the Instagram Graph API (Content Publishing).

Needs (see the setup steps in the README / chat): an Instagram Business or Creator account linked to a Facebook Page, a Meta
developer app, and two values in secrets/keys.env:
    IG_USER_ID=<instagram business account id>
    IG_ACCESS_TOKEN=<long-lived page access token>
Instagram downloads the video from a PUBLIC https URL, so this module serves ONLY clips/<id>/clip.mp4 and thumbnail.jpg on a
separate local port (not the ClipForge UI/API) and opens a free Cloudflare quick tunnel to it if `cloudflared` is installed
(or set IG_PUBLIC_URL to your own public base URL for that port).
Instagram has no scheduled-publish option in this API, so the queue publishes at the slot time while ClipForge is running.
"""
import atexit, datetime, json, os, re, shutil, subprocess, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from . import config, store

PORT = 8801
_state = {"tunnel": None, "msg": "", "started": False}
_lock = threading.Lock()


def configured():
    return bool(os.environ.get("IG_USER_ID") and os.environ.get("IG_ACCESS_TOKEN"))


def status():
    return {"configured": configured(), "public_url": _state["tunnel"], "msg": _state["msg"]}


def _call(method, path, **params):
    # IG_API_HOST: graph.facebook.com (Facebook Login + Page token, default) or graph.instagram.com (Instagram Login token)
    GRAPH = "https://" + os.environ.get("IG_API_HOST", "graph.facebook.com") + "/" + os.environ.get("IG_API_VERSION", "v27.0")
    params["access_token"] = os.environ["IG_ACCESS_TOKEN"]
    data = urllib.parse.urlencode(params)
    if method == "GET":
        req = urllib.request.Request(f"{GRAPH}/{path}?{data}")
    else:
        req = urllib.request.Request(f"{GRAPH}/{path}", data=data.encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e)["error"]["message"]
        except Exception:
            msg = str(e)
        raise RuntimeError("Instagram: " + msg)


# ---------------------------------------------------------------- public media server + tunnel
class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(config.clips_dir()), **k)

    def _ok(self):
        return re.fullmatch(r"/[\w.\-]+/(clip\.mp4|thumbnail\.jpg)", self.path.split("?")[0]) is not None

    def do_GET(self):
        super().do_GET() if self._ok() else self.send_error(404)

    def do_HEAD(self):
        super().do_HEAD() if self._ok() else self.send_error(404)

    def log_message(self, *a):
        pass


def _tunnel(exe):
    p = subprocess.Popen([exe, "tunnel", "--url", f"http://127.0.0.1:{PORT}", "--no-autoupdate"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    atexit.register(p.terminate)
    for line in p.stdout:                     # keep draining so the pipe never blocks
        m = re.search(r"https://[\w-]+\.trycloudflare\.com", line)
        if m:
            _state["tunnel"], _state["msg"] = m.group(0), "ready"
    _state["tunnel"], _state["msg"] = None, "tunnel stopped"


def start_media():
    with _lock:
        if _state["started"] or not configured():
            return
        _state["started"] = True
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
    except OSError as e:
        _state["msg"] = f"port {PORT} busy: {e}"
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = os.environ.get("IG_PUBLIC_URL", "").rstrip("/")
    if base:
        _state["tunnel"], _state["msg"] = base, "using IG_PUBLIC_URL"
        return
    exe = shutil.which("cloudflared")
    if not exe:                               # winget installs here; a running session may not have it on PATH yet
        exe = next((f for f in (r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
                                r"C:\Program Files\cloudflared\cloudflared.exe") if os.path.exists(f)), None)
    if not exe:
        _state["msg"] = "install cloudflared (winget install Cloudflare.cloudflared) or set IG_PUBLIC_URL"
        return
    _state["msg"] = "starting tunnel..."
    threading.Thread(target=_tunnel, args=(exe,), daemon=True).start()


# ---------------------------------------------------------------- publishing
def caption(m):
    if m.get("ig_caption"):
        return m["ig_caption"][:2200]
    lines = [l for l in (m.get("description") or "").splitlines() if "youtu" not in l.lower()]
    text = re.sub(r"#shorts\b", "", "\n".join(lines), flags=re.I).strip()
    return f"{m['title']}\n\n{text}".strip()[:2200]


def publish(cid):
    if not configured():
        raise RuntimeError("Instagram is not set up: add IG_USER_ID and IG_ACCESS_TOKEN to secrets/keys.env")
    base = _state["tunnel"]
    if not base:
        raise RuntimeError("No public video URL yet (" + (_state["msg"] or "tunnel not started") + ")")
    m = store.load(cid)
    if m.get("instagram_id"):
        raise RuntimeError("Already posted to Instagram")
    uid = os.environ["IG_USER_ID"]
    params = dict(media_type="REELS", video_url=f"{base}/{cid}/clip.mp4", caption=caption(m), share_to_feed="true")
    if (store.folder(cid) / "thumbnail.jpg").exists():
        params["cover_url"] = f"{base}/{cid}/thumbnail.jpg"
    container = _call("POST", f"{uid}/media", **params)["id"]
    for _ in range(72):                       # up to ~6 minutes of Instagram processing
        s = _call("GET", container, fields="status_code,status")
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError("Instagram could not process the video: " + str(s.get("status")))
        time.sleep(5)
    else:
        raise RuntimeError("Instagram is still processing the video (timed out)")
    media = _call("POST", f"{uid}/media_publish", creation_id=container)["id"]
    try:
        link = _call("GET", media, fields="permalink").get("permalink")
    except Exception:
        link = None
    return store.update(cid, instagram_id=media, instagram_url=link,
                        instagram_at=datetime.datetime.now().isoformat(timespec="seconds"), ig_post=None)


def publish_async(cid):
    store.update(cid, ig_post={"state": "posting"})

    def run():
        try:
            publish(cid)
        except Exception as e:
            store.update(cid, ig_post={"state": "error", "error": str(e)[:300]})
    threading.Thread(target=run, daemon=True).start()


def stats(media_id):
    """views / likes / comments for one Reel."""
    out = {"views": None, "likes": None, "comments": None}
    try:
        d = _call("GET", media_id, fields="like_count,comments_count")
        out["likes"], out["comments"] = d.get("like_count"), d.get("comments_count")
    except Exception as e:
        out["error"] = str(e)[:150]
    for metric in ("views", "plays"):         # 'views' on current API versions, 'plays' on older ones
        try:
            d = _call("GET", f"{media_id}/insights", metric=metric)
            out["views"] = (d.get("data") or [{}])[0].get("values", [{}])[0].get("value")
            break
        except Exception as e:
            out.setdefault("error", str(e)[:150])
    return out


if __name__ == "__main__":
    # python -m clipforge.instagram whoami   -> prints the Instagram account id(s) this token can use (never prints the token)
    import sys
    if sys.argv[1:] == ["whoami"]:
        if not os.environ.get("IG_ACCESS_TOKEN"):
            raise SystemExit("Set IG_ACCESS_TOKEN in secrets/keys.env first")
        try:
            r = _call("GET", "me/assigned_instagram_accounts", fields="id,username")
        except RuntimeError:                       # Facebook-Login page tokens: look the account up through the Page instead
            r = _call("GET", "me/accounts", fields="name,instagram_business_account{id,username}")
        print(json.dumps(r, indent=1))
    else:
        print("usage: python -m clipforge.instagram whoami")
