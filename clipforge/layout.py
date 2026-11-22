"""Find the streamer's face-cam overlay so it can be cut out and shown in its own panel.
Samples frames, runs OpenCV face detection, keeps small faces (a cam overlay, not in-game characters) that sit
at the same spot in several frames, and expands them to a cam box. Cached per source in <source>.layout.json
(edit that file to correct the box: {"cam": [x, y, w, h]} in source pixels, or {"cam": null} for no cam)."""
import json, subprocess, tempfile
from pathlib import Path
import numpy as np
from . import config


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    j = json.loads(r.stdout)
    return int(j["streams"][0]["width"]), int(j["streams"][0]["height"]), float(j["format"]["duration"])


def detect_cam(path, n=10):
    import cv2
    W, H, dur = probe(path)
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    tmp = Path(tempfile.mkdtemp())
    boxes = []
    for i in range(n):
        t = dur * (i + 0.5) / n
        f = tmp / f"{i}.jpg"
        subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=960:-2", str(f)])
        img = cv2.imread(str(f))
        if img is None:
            continue
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        sc = W / img.shape[1]
        for (x, y, w, h) in casc.detectMultiScale(g, 1.1, 6, minSize=(30, 30)):
            if h * sc < 0.30 * H:                       # webcam faces are small; ignore close-ups
                boxes.append([x * sc, y * sc, w * sc, h * sc])
    if len(boxes) < 3:
        return None
    b = np.array(boxes)
    cx, cy = b[:, 0] + b[:, 2] / 2, b[:, 1] + b[:, 3] / 2
    mx, my = np.median(cx), np.median(cy)
    keep = b[(abs(cx - mx) < 0.06 * W) & (abs(cy - my) < 0.08 * H)]   # same place in many frames = overlay
    if len(keep) < max(3, n // 3):
        return None
    fx, fy, fw, fh = np.median(keep, axis=0)
    bw = fw * 2.0
    bh = min(fh * 2.5, H * 0.45)
    x = fx + fw / 2 - bw / 2
    y = fy + fh / 2 - bh * 0.5
    x = min(max(0, x), W - bw)
    y = min(max(0, y), H - bh)
    return [int(x) // 2 * 2, int(y) // 2 * 2, int(bw) // 2 * 2, int(bh) // 2 * 2]


def get(path):
    """Layout dict {"cam": [x,y,w,h] | None, "size": [W,H]} cached next to the source file."""
    p = Path(path)
    f = p.with_suffix(".layout.json")
    W, H, _ = probe(p)
    if f.exists():
        d = json.loads(f.read_text())
    else:
        try:
            cam = detect_cam(p)
        except Exception as e:
            print("cam detection failed:", e)
            cam = None
        d = {"cam": cam}
        f.write_text(json.dumps(d))
    d["size"] = [W, H]
    return d


def _overlay_scenes(path, start, end, overlay, fps=2, min_sat=105, min_len=0.9):
    """Webcam-only scenes found by the corner overlay's coloured border: it is saturated while the game is shown and
    vanishes when the cam fills the frame. overlay = [x, y, w, h] of the overlay's outer edge in source pixels
    (set it in <source>.layout.json as "overlay")."""
    import cv2
    W, H, _ = probe(path)
    s = 960 / W
    ox, oy, ow, oh = (v * s for v in overlay)
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", str(path),
                    "-vf", f"fps={fps},scale=960:-2", str(tmp / "%04d.jpg")])
    sat = []
    for f in sorted(tmp.glob("*.jpg")):
        img = cv2.imread(str(f))
        if img is None:
            continue
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        top = hsv[int(oy):int(oy) + 7, int(ox) + 2:int(ox + ow)][..., 1].mean()
        left = hsv[int(oy) + 3:int(oy + oh), int(ox):int(ox) + 6][..., 1].mean()
        sat.append(max(top, left))
    full = [v < min_sat for v in sat]
    sm = [sum(full[max(0, k - 1):k + 2]) >= 2 for k in range(len(full))]          # 3-sample majority smooths one-frame blips
    iv, t0 = [], None
    for k, v in enumerate(sm + [False]):
        if v and t0 is None:
            t0 = k / fps
        elif not v and t0 is not None:
            iv.append([round(t0, 2), round(k / fps, 2)])
            t0 = None
    return {"intervals": [i for i in iv if i[1] - i[0] >= min_len], "x": 0.5}


def fullcam_scenes(path, start, end, fps=2, min_face=0.30, overlay=None):
    """Stretches of the clip where the streamer's webcam fills the whole frame (a large face, e.g. between rounds).
    Returns {"intervals": [[t0, t1], ...] (seconds from the clip start), "x": face centre as a fraction of the width}.
    With `overlay` (the corner cam's outer rectangle) the border colour decides; otherwise a large detected face does.
    Two samples in a row must agree before the state flips, and an undetected face keeps the previous state."""
    import cv2
    if overlay:
        return _overlay_scenes(path, start, end, overlay, fps)
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", str(path),
                    "-vf", f"fps={fps},scale=480:-2", str(tmp / "%04d.jpg")])
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    obs, xs = [], []
    for f in sorted(tmp.glob("*.jpg")):
        img = cv2.imread(str(f))
        if img is None:
            obs.append(None)
            continue
        faces = casc.detectMultiScale(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 1.1, 6, minSize=(24, 24))
        if len(faces) == 0:
            obs.append(None)
            continue
        x, y, w, h = max(faces, key=lambda b: b[3])
        big = h / img.shape[0] >= min_face
        obs.append(big)
        if big:
            xs.append((x + w / 2) / img.shape[1])
    state, run, states = False, 0, []
    for o in obs:
        if o is None or o == state:
            run = 0
        else:
            run += 1
            if run >= 2:
                state, run = o, 0
        states.append(state)
    iv, t0 = [], None
    for k, s in enumerate(states + [False]):
        if s and t0 is None:
            t0 = k / fps
        elif not s and t0 is not None:
            iv.append([round(max(0, t0 - 1 / fps), 2), round(k / fps, 2)])
            t0 = None
    iv = [i for i in iv if i[1] - i[0] >= 1.0]
    return {"intervals": iv, "x": round(float(np.median(xs)), 3) if xs else 0.5}
