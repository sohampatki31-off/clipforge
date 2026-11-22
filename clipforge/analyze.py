"""Find the moments worth clipping.

Signals (ideas borrowed from clipping-gta-6 / lxgic-clipper):
  loudness  - peaks above the video's own normal level
  jump      - sudden rise vs the previous seconds (screams, reactions, explosions)
  heatmap   - YouTube "Most replayed" graph, when the source has one
  keywords  - hype / GTA words in the Whisper transcript of each candidate
"""
import subprocess, json, threading
import numpy as np
from . import config

SR = 16000
_model = None
_model_name = None
_wlock = threading.Lock()   # one Whisper run at a time (CPU heavy); everything else runs in parallel


def audio_db(path):
    """Per-second loudness (dB) of the file's audio."""
    raw = subprocess.run([config.FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR),
                          "-f", "s16le", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    n = len(a) // SR
    if n == 0:
        return np.zeros(0)
    a = a[: n * SR].reshape(n, SR)
    return 20 * np.log10(np.sqrt((a ** 2).mean(axis=1)) + 1e-6)


def norm(x):
    if len(x) == 0:
        return x
    lo, hi = np.percentile(x, 5), np.percentile(x, 99)
    return np.clip((x - lo) / (hi - lo + 1e-9), 0, 1)


def heat_series(info, n):
    h = np.zeros(n)
    for seg in (info or {}).get("heatmap") or []:
        a, b = int(seg["start_time"]), int(np.ceil(seg["end_time"]))
        h[a:min(b, n)] = seg["value"]
    return h


def signal_score(path, info, w):
    db = audio_db(path)
    n = len(db)
    if n == 0:
        return np.zeros(0), 0
    loud = norm(db - np.median(db))
    jump = np.zeros(n)
    for t in range(5, n):
        jump[t] = db[t] - db[t - 5:t].mean()
    jump = norm(np.clip(jump, 0, None))
    heat = norm(heat_series(info, n))
    has_heat = heat.any()
    wl, wj, wh = w["loudness"], w["jump"], w["heatmap"] if has_heat else 0
    chat = np.zeros(n)
    if w.get("chat", 0) and path and "chunk_" in str(path):          # live chunk: add where the chat reacted (see chatsignal.py)
        try:
            from . import chatsignal
            chat = chatsignal.series(chatsignal.events_for(path, n), n)
        except Exception as e:
            print("chat signal skipped:", e)
    wc = w.get("chat", 0) if chat.any() else 0
    s = (wl * loud + wj * jump + wh * heat + wc * chat) / (wl + wj + wh + wc)
    k = np.ones(5) / 5
    return np.convolve(s, k, mode="same"), n


def pick_windows(score, n, cc, limit):
    lo, tgt, hi = cc["min_seconds"], cc["target_seconds"], cc["max_seconds"]
    s = score.copy()
    out = []
    for _ in range(limit * 3):
        t = int(s.argmax())
        if s[t] <= 0:
            break
        start = max(0, t - int(tgt * 0.6))
        end = min(n, start + tgt)
        start = max(0, end - tgt)
        if end - start >= lo:
            out.append({"start": start, "end": end, "peak": t, "signal": float(score[t])})
        s[max(0, t - tgt):t + tgt] = 0
    return out


def transcribe_cloud(path, start, end, language=None):
    """One window through the FreeLLMAPI router's /audio/transcriptions (free cloud Whisper). Returns [{start, end, text, words: []}]
    (one segment, no word times, so no captions can be built from it), or None when the router is not available so the caller can
    use the local model. language=None lets the model detect it, which reads code-switching Hinglish/Marathi far better than a forced one."""
    import os, urllib.request, uuid
    f = config.load().get("ai", {}).get("freellm", {})
    if not (os.environ.get("FREELLM_API_KEY") and f.get("enabled", True) and f.get("transcribe", True)):
        return None
    try:
        mp3 = subprocess.run([config.FFMPEG, "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", str(path), "-vn", "-ac", "1",
                              "-ar", "16000", "-b:a", "32k", "-f", "mp3", "-"], capture_output=True, check=True).stdout
        b = uuid.uuid4().hex
        parts = [("model", "auto"), ("response_format", "json")] + ([("language", language)] if language else [])
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in parts)
        body += (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="w.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n').encode() + mp3
        body += f"\r\n--{b}--\r\n".encode()
        req = urllib.request.Request(f.get("base_url", "http://localhost:3001/v1").rstrip("/") + "/audio/transcriptions", data=body, headers={
            "Authorization": "Bearer " + os.environ["FREELLM_API_KEY"], "Content-Type": f"multipart/form-data; boundary={b}"})
        text = (json.load(urllib.request.urlopen(req, timeout=int(f.get("timeout", 60)))).get("text") or "").strip()
    except Exception as e:
        print("cloud transcription failed, using the local model:", str(e)[:100])
        return None
    return [{"start": 0.0, "end": float(end - start), "text": text, "words": []}] if text else []


def transcribe(path, start, end, model_name, language="en"):
    """Whisper transcript of one window -> list of {start,end,text} (times relative to the window).
    language: "en" by default; None lets Whisper detect it (Hindi / Marathi streams need a multilingual model such as "small")."""
    global _model, _model_name
    if language != "en":                      # other languages: a free cloud Whisper through the local router is far faster than the CPU
        segs = transcribe_cloud(path, start, end, language)
        if segs is not None:
            return segs
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return []
    raw = subprocess.run([config.FFMPEG, "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", str(path),
                          "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768  # array input avoids PyAV decoding
    with _wlock:
        if _model is None or _model_name != model_name:                 # reload when a stream needs a different model
            _model = WhisperModel(model_name, device="cpu", compute_type="int8")
            _model_name = model_name
        segs, _ = _model.transcribe(audio, vad_filter=True, language=language, word_timestamps=True)
        segs = list(segs)
    return [{"start": s.start, "end": s.end, "text": s.text.strip(),
             "words": [{"w": w.word.strip(), "start": w.start, "end": w.end} for w in (s.words or [])]} for s in segs]


def kw_score(text, kws):
    t = text.lower()
    return min(1.0, sum(1 for k in kws if k in t) / 4)


def find_clips(path, info, cfg, log=print):
    cc, w = cfg["clip"], cfg["weights"]
    log("Scanning audio for loud / exciting moments…")
    score, n = signal_score(path, info, w)
    if n < cc["min_seconds"]:
        log("Video too short")
        return []
    asr = cfg["asr"]
    lang = asr.get("language", "en")

    def listen(win):
        try:
            win["segments"] = transcribe(path, win["start"], win["end"], asr["model"], lang)
        except Exception as e:  # whisper missing / failed: still usable by signal alone
            log(f"transcribe skipped: {e}")
            win["segments"] = []
        win["transcript"] = " ".join(s["text"] for s in win["segments"])

    if lang != "en":
        # Hindi / Marathi / auto: the English hype-word list cannot score the speech, so the choice is made on audio + chat alone and
        # ONLY the chosen moments are transcribed (for titles and captions). That is half the speech-recognition work on a CPU.
        wins = pick_windows(score, n, cc, cc["max_per_source"])[: cc["max_per_source"]]      # the picker returns up to 3x the limit, strongest first
        for win in wins:
            win["kw"], win["score"] = 0.0, round(win["signal"], 3)
        wins = sorted((x for x in wins if x["score"] >= cc["min_score"]), key=lambda x: -x["score"])
        log(f"{len(wins)} moments chosen from audio and chat - transcribing only those")
        for i, win in enumerate(wins, 1):
            listen(win)
            log(f"transcribed {i}/{len(wins)}")
        return wins
    wins = pick_windows(score, n, cc, cc["max_per_source"] * 2)
    log(f"{len(wins)} candidate moments - transcribing them")
    wk = w["keywords"]
    for i, win in enumerate(wins, 1):
        listen(win)
        win["kw"] = kw_score(win["transcript"], cfg["keywords"])
        win["score"] = round((win["signal"] + wk * win["kw"]) / (1 + wk), 3)
    wins = [x for x in wins if x["score"] >= cc["min_score"]]
    wins.sort(key=lambda x: -x["score"])
    return wins[: cc["max_per_source"]]
