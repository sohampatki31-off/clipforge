"""Job queue: URL / file -> download -> find moments -> render clips -> SEO -> (optional) upload."""
import json, queue, re, subprocess, sys, threading, time, uuid, datetime
from pathlib import Path
from . import config, agent, layout as layout_mod, analyze, render, seo, store, youtube, ai

JOBS = {}          # id -> job dict (newest last)
Q = queue.Queue()
_lock = threading.Lock()


def new_job(kind, target, **opts):
    j = {"id": uuid.uuid4().hex[:8], "kind": kind, "target": target, "status": "queued", "log": [],
         "clips": [], "created": time.time(), "opts": opts}
    JOBS[j["id"]] = j
    Q.put(j["id"])
    return j


def _log(j, msg):
    j["log"].append(msg)
    j["log"] = j["log"][-40:]


def download(url, j):
    sec = j["opts"].get("section")                     # [start_s, end_s]: fetch only this part of a long stream
    _log(j, "Downloading with yt-dlp…" if not sec else f"Downloading only {int(sec[0]) // 60}-{int(sec[1]) // 60} min of the stream…")
    out = config.SOURCES / ("%(id)s.%(ext)s" if not sec else f"%(id)s_s{int(sec[0])}.%(ext)s")
    cmd = [sys.executable, "-m", "yt_dlp", "--js-runtimes", "node", "--no-playlist", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
           "--merge-output-format", "mp4", "--write-info-json", "-o", str(out), "--print", "after_move:filepath", url]
    ck = config.ROOT / "secrets" / "cookies.txt"        # optional: a YouTube login exported from the browser, for "confirm you're not a bot" blocks
    if ck.exists():
        cmd[-1:-1] = ["--cookies", str(ck)]
    if sec:
        # copy the section as it is (cut at the nearest keyframe, a few seconds off at most); the exact-cut option re-encodes
        # the whole section and took hours for 45 minutes of 1080p
        cmd[-1:-1] = ["--download-sections", f"*{int(sec[0])}-{int(sec[1])}"]
    for attempt in range(3):                           # a dropped connection can leave a short file that still looks finished
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            err = "yt-dlp failed: " + r.stderr[-300:]
        else:
            path = Path(r.stdout.strip().splitlines()[-1])
            err = None
            ij = path.with_suffix(".info.json")
            info = json.loads(ij.read_text()) if ij.exists() else {}
            want = (sec[1] - sec[0]) if sec else info.get("duration")
            if want:
                try:
                    got = layout_mod.probe(path)[2]
                    if got < 0.9 * float(want):
                        err = f"download incomplete: {int(got)} s of {int(want)} s"
                        path.unlink(missing_ok=True)
                except Exception as e:
                    err = f"downloaded file is unreadable: {str(e)[:80]}"
                    path.unlink(missing_ok=True)
            if not err:
                return path, info
        _log(j, f"{err}; retry {attempt + 1}/3" if attempt < 2 else err)
    raise RuntimeError(err)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "clip"


def process(j):
    cfg = config.load()
    j["status"] = "running"
    kind, target = j["kind"], j["target"]
    if kind == "url":
        path, info = download(target, j)
    else:  # local file or live chunk
        path = Path(target)
        info = j["opts"].get("info", {})
        if j["opts"].get("live") and (store.is_processed(path.resolve()) or any(c.get("source_file") == str(path.resolve()) for c in store.all_clips())):
            _log(j, "Chunk already processed - skipping")
            store.mark_processed(path.resolve())
            j["status"] = "done"
            return
    src = {"title": info.get("title") or j["opts"].get("title") or path.stem, "channel": info.get("uploader") or j["opts"].get("channel", ""),
           "url": info.get("webpage_url") or j["opts"].get("url", "")}
    if j["opts"].get("game"):
        src["game"] = j["opts"]["game"]                  # e.g. "GTA 6": lets the title writer use the game's hashtags for a live stream
    cfg_run = json.loads(json.dumps(cfg))
    if j["opts"].get("mode"):
        cfg_run["clip"]["mode"] = j["opts"]["mode"]
    if j["opts"].get("captions") is False or str(info.get("language") or "").lower().startswith("hi"):
        cfg_run["clip"]["captions"] = False             # Hindi streams: no captions (the speech model is English-only)
        _log(j, "Captions off for this source")
    if "asr_language" in j["opts"]:                     # per-stream speech settings (Hindi / Marathi streams need a multilingual model)
        cfg_run["asr"]["language"] = j["opts"]["asr_language"]          # None = let Whisper detect the language
    if j["opts"].get("asr_model"):
        cfg_run["asr"]["model"] = j["opts"]["asr_model"]
    if j["opts"].get("max_clips"):
        cfg_run["clip"]["max_per_source"] = int(j["opts"]["max_clips"])
    cam = j["opts"].get("cam")                          # preset face-cam box [x, y, w, h] for a stream whose cam is always in the same place
    if cam and not path.with_suffix(".layout.json").exists():
        path.with_suffix(".layout.json").write_text(json.dumps({"cam": cam}))
    lay = layout_mod.get(path) if cfg_run["clip"]["mode"] == "shorts" else None
    _log(j, f"Face cam: {lay['cam'] if lay and lay['cam'] else 'not found'}")
    wins = analyze.find_clips(path, info, cfg_run, lambda m: _log(j, m))
    if j["opts"].get("agent"):                       # humour agent: one cheap call rates this chunk's best moments
        n = agent.rate(wins, cfg_run)
        if n is None:
            _log(j, "Humour agent unavailable (budget/API) - keeping top 2 unrated moments")
            wins = wins[:2]
        else:
            _log(j, f"Humour agent: {n} hype moment(s)")
            if cfg_run["agent"]["only_starred"]:
                wins = [w for w in wins if w.get("star")]
    _log(j, f"{len(wins)} clips selected - rendering")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    for i, w in enumerate(wins, 1):
        cid = f"{stamp}_{slug(src['title'])}_{i:02d}"
        d = store.folder(cid)
        d.mkdir(parents=True, exist_ok=True)
        try:                                         # webcam-only scenes get the full 9:16 frame instead of an empty cam panel
            fcam = (layout_mod.fullcam_scenes(path, w["start"], w["end"], overlay=lay.get("overlay"))
                    if lay and lay.get("cam") else None)
        except Exception as e:
            _log(j, f"full-cam scene check skipped: {e}")
            fcam = None
        render.render(path, w["start"], w["end"], d / "clip.mp4", cfg_run["clip"]["mode"],
                      w["segments"], cfg_run["clip"]["captions"], lay, fcam)
        dur = w["end"] - w["start"]
        subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(dur * 0.4), "-i", str(d / "clip.mp4"), "-frames:v", "1", "-vf", "scale=360:-2", str(d / "clip.jpg")])
        meta = {"title": seo.generate_title({"transcript": w["transcript"]}, cfg_run), "description": "", "tags": [], "thumb_text": ""}
        meta.update(id=cid, source=src, source_file=str(path.resolve()), peak=w["peak"], ai=None, stream=(j["opts"].get("title") if j["opts"].get("live") else None), stream_url=(j["opts"].get("url") if j["opts"].get("live") else None), status="new", approved=False, generated=False, star=bool(w.get("star")), hype=w.get("hype"), hype_label=w.get("label"), transcript=w["transcript"], start=w["start"], end=w["end"], score=w["score"], signal=round(w.get("signal",0),3), kw=round(w.get("kw",0),3), duration=dur,
                    mode=cfg_run["clip"]["mode"], created=datetime.datetime.now().isoformat(timespec="seconds"))
        store.save(cid, meta)
        j["clips"].append(cid)
        if j["opts"].get("defer_metadata"):      # the live worker writes all titles/covers of a piece in parallel after rendering
            _log(j, f"Clip {i}/{len(wins)}: rendered")
            continue
        try:                       # never leave the placeholder title: write the real title, description, tags and cover now
            from . import generate
            _log(j, f"Clip {i}/{len(wins)}: writing title, description and cover…")
            meta = generate.generate_all(cid, force_title=True)
        except Exception as e:     # model busy: the clip stays "not generated" (the Generate button / retry fills it in later)
            _log(j, f"Title will be written later ({str(e)[:90]})")
        _log(j, f"Clip {i}/{len(wins)}: {meta['title']}")
        if cfg["youtube"]["auto_upload"] or j["opts"].get("auto_upload"):
            try:
                youtube.upload(cid)
                _log(j, f"Uploaded {cid}")
            except Exception as e:
                _log(j, f"Upload failed: {e}")
    if kind != "url":
        store.mark_processed(Path(path).resolve())
    elif cfg["clip"].get("delete_source_after", True) and j["clips"]:
        try:                                            # the clips are rendered: the big downloaded video is no longer needed
            size = Path(path).stat().st_size
            Path(path).unlink()
            _log(j, f"Deleted the downloaded source ({size / 1e9:.1f} GB); the clips are kept")
        except OSError as e:
            _log(j, f"Could not delete the source: {e}")
    j["status"] = "done"


def worker():
    while True:
        jid = Q.get()
        j = JOBS[jid]
        try:
            process(j)
        except Exception as e:
            j["status"] = "error"
            _log(j, f"ERROR: {e}")


def start():
    for _ in range(max(1, int(config.load().get("workers", 3)))):
        threading.Thread(target=worker, daemon=True).start()
