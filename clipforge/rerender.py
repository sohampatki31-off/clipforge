"""Re-render an existing clip from its source with the current layout (face-cam fixes, the brand border instead of blur,
captions off for Hindi). Local only: nothing is uploaded, deleted or changed on YouTube/Instagram. The old video is kept
as clip_v1.mp4. Existing captions are reused, so no speech recognition runs.
    python -m clipforge.rerender <clip-id> [<clip-id> ...]"""
import json, shutil, subprocess, sys
from pathlib import Path
from . import analyze, config, layout, render, store


def is_hindi(src):
    """yt-dlp stores the video's language next to the download (<id>.info.json)."""
    try:
        lang = json.loads(Path(src).with_suffix(".info.json").read_text(encoding="utf-8")).get("language")
        return str(lang or "").lower().startswith("hi")
    except Exception:
        return False


def rerender(cid):
    m = store.load(cid)
    src = m.get("source_file")
    if not (src and Path(src).exists()):
        raise RuntimeError("source video is gone; cannot re-render")
    d = store.folder(cid)
    cfg = config.load()
    mode = m.get("mode", "shorts")
    lay = layout.get(src) if mode == "shorts" else None
    hindi = is_hindi(src)
    captions = bool(cfg["clip"]["captions"]) and not hindi
    ass = d / "clip.ass"
    segs = None
    if captions and not ass.exists():                   # only transcribe when there is no caption file to reuse
        segs = analyze.transcribe(src, m["start"], m["end"], cfg["asr"]["model"])
    if not (d / "clip_v1.mp4").exists():
        shutil.copy2(d / "clip.mp4", d / "clip_v1.mp4")        # keep the original once
    fc = layout.fullcam_scenes(src, m["start"], m["end"], overlay=lay.get("overlay")) if lay and lay.get("cam") else None
    keep = d / "clip.ass.keep"
    if captions and ass.exists():
        shutil.copyfile(ass, keep)
    render.render(src, m["start"], m["end"], d / "clip.mp4", mode, segs, captions, lay, fc, ass_file=keep if keep.exists() else None)
    if keep.exists():
        keep.unlink()
    if hindi and ass.exists():
        ass.unlink()                                    # old English-model captions on a Hindi stream were garbage
    subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(m["duration"] * 0.4), "-i", str(d / "clip.mp4"),
                    "-frames:v", "1", "-vf", "scale=360:-2", str(d / "clip.jpg")])
    store.update(cid, rerendered=True, cam=(lay or {}).get("cam"), captions=captions)
    return {"id": cid, "cam": (lay or {}).get("cam"), "fullcam": (fc or {}).get("intervals"), "captions": captions}


if __name__ == "__main__":
    for c in sys.argv[1:]:
        print(rerender(c))
