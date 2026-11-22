"""Reel / Shorts cover: the free FreeLLMAPI image model draws a vertical background, WE add the headline text (AI image
models garble lettering), plus a small series tag. Writes clips/<id>/thumbnail.jpg (1080x1920), which Instagram uses as the
Reel cover and YouTube as the custom thumbnail. Needs FREELLM_API_KEY; falls back to a plain video frame + text if the
router cannot draw. Nothing is posted by this module.
    python -m clipforge.cover <clip-id> [<clip-id> ...]"""
import base64, json, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path
from . import config, store, thumbnails

STYLE = ("Cinematic third-person open-world crime game screenshot, realistic, one single wide shot, highly detailed, "
         "dramatic lighting and time of day exactly as the scene says.")


def _cfg():
    return config.load().get("cover", {})


def _scene(m):
    """What the background should depict: one short, concrete, text-free visual description written by the free text model.
    Title words are NOT passed on directly, because the image model then tries to paint them as garbled lettering."""
    try:
        from . import ai
        j = ai.text_json("", "Describe in at most 25 words ONE vivid visual scene for a cinematic poster background based on this "
                         f"gaming clip. Only physical things and action: vehicles, people from behind or as silhouettes, city, weather, "
                         f"lighting. No words, signs, numbers, logos, game names or characters' faces.\nClip title: {m.get('title')}\n"
                         f"What happens: {(m.get('transcript') or '')[:300]}\nReturn ONLY JSON {{\"scene\": \"...\"}}", tag="cover_scene")
        s = re.sub(r"\s+", " ", str(j["scene"])).strip()
        if s:
            return s[:200]
    except Exception as e:
        print("cover: scene description failed, using a generic one:", str(e)[:100])
    return "a stolen car speeding through a neon city street at sunset, police lights in the distance"


def from_note(m, note):
    """Scene + headline for a cover, written from the owner's own description / instructions. Returns (scene, headline).
    The owner talks casually (English / Hinglish / Marathi, voice-typed); the text model turns that into a precise image prompt
    that keeps EVERY concrete detail they gave (how many vehicles, where each one is, what moves where, the camera angle),
    because a short generic scene made the image model draw a random crash instead of the shot the owner described."""
    from . import ai
    j = ai.text_json("", "You are the art director for the cover of a YouTube Short about GTA 6. The channel owner watched the clip "
                     "and describes, casually and maybe voice-typed or in Hindi/Marathi, the picture they want. Turn it into a precise "
                     "prompt for an image model.\nRules for \"scene\" (40-90 words, English):\n"
                     "- keep EVERY concrete detail the owner gives: number of vehicles/people, their exact positions and directions, "
                     "what is moving where, what touches what, the moment captured\n"
                     "- describe the composition: camera angle and distance, what is in the foreground / middle / background\n"
                     "- add cinematic lighting, weather and motion (sparks, debris, motion blur) only where it fits the owner's idea\n"
                     "- the upper-middle third stays calm (dark sky or road) because a headline is printed there\n"
                     "- only physical things: no words, signs, numbers, logos, license plates, UI, or faces\n"
                     "- if the owner's wording is unclear, choose the most dramatic reading that still matches it; do not add events they did not describe\n"
                     f"OWNER'S DESCRIPTION: {note[:1200]}\nClip title (context only): {m.get('title')}\n"
                     "Return ONLY JSON {\"scene\": \"...\", \"headline\": \"2-4 punchy English words for the cover text, about what "
                     "the owner describes, no false claims\"}", tag="cover_scene")
    scene = re.sub(r"\s+", " ", str(j.get("scene") or "")).strip()[:560] or _scene(m)
    head = re.sub(r"\s+", " ", str(j.get("headline") or "")).strip()[:30] or None
    return scene, head


def _draw(prompt):
    f = config.load().get("ai", {}).get("freellm", {})
    base = f.get("base_url", "http://localhost:3001/v1").rstrip("/")
    last = None
    # Good models by name, best first. "auto" would also pick pollinations/sana, which ignores the scene and stamps a
    # watermark, so it is only used when cover.allow_weak_model is true in config.yaml.
    models = list(_cfg().get("models") or MODELS)
    if _cfg().get("allow_weak_model"):
        models.append("auto")
    for model in models:
        body = json.dumps({"model": model, "prompt": prompt, "size": "1024x1792", "n": 1}).encode()
        for attempt in range(int(_cfg().get("attempts", 2))):
            try:
                req = urllib.request.Request(base + "/images/generations", data=body, headers={
                    "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["FREELLM_API_KEY"]})
                d = json.load(urllib.request.urlopen(req, timeout=int(_cfg().get("timeout", 150))))
                via = d.get("provider", "?") + "/" + d.get("model", "?")
                if "pollinations" in via and not _cfg().get("allow_weak_model"):
                    raise RuntimeError("router answered with the weak pollinations model")
                return base64.b64decode(d["data"][0]["b64_json"]), via
            except urllib.error.HTTPError as e:
                last = RuntimeError(f"{model}: {e.read().decode(errors='replace')[:160]}")
                if e.code in (400, 404, 429, 502, 503):     # no key / quota used up / unknown model: try the next model
                    break
                time.sleep(3)
            except Exception as e:
                last = e
                time.sleep(3)
    try:
        return _nvidia(prompt)
    except NoNvidiaKey:
        pass
    except Exception as e:
        last = RuntimeError(f"nvidia: {str(e)[:120]}")
    if _cfg().get("pollinations_flux", True):                 # next: Pollinations' own FLUX (free, no key, ~5 s, a small mark we crop)
        try:
            return _pollinations(prompt)
        except Exception as e:
            last = RuntimeError(f"pollinations flux: {str(e)[:120]}")
    msg = str(last)[:160]
    if "no usable keys" in msg or "quota" in msg.lower() or "429" in msg:
        raise ImageQuotaError("every free image model is used up right now (Cloudflare FLUX resets at 05:30 IST, Pollinations is "
                              "limited to one image per 45 s). Your current cover was kept - try again in a minute.")
    raise RuntimeError(f"image model failed: {msg}")


class NoNvidiaKey(RuntimeError):
    pass


# NVIDIA's hosted image models (build.nvidia.com, free credits per account). The request body differs per model.
NVIDIA_MODELS = [        # tested on this account: klein ~5 s and good; schnell / dev were timing out (queued on NVIDIA's side); SD 3.5 is 404
    ("black-forest-labs/flux.2-klein-4b", lambda w, h, seed, p: {"prompt": p, "width": w, "height": h, "steps": 4}),
    ("black-forest-labs/flux.1-dev", lambda w, h, seed, p: {"prompt": p, "mode": "base", "cfg_scale": 3.5, "width": w, "height": h, "steps": 28}),
    ("black-forest-labs/flux.1-schnell", lambda w, h, seed, p: {"prompt": p, "width": w, "height": h, "steps": 4}),
]


def nvidia_keys():
    """Every NVIDIA key you pasted into secrets/image_keys.env: NVIDIA_API_KEY, NVIDIA_API_KEY_2, NVIDIA_API_KEY_3, ..."""
    ks = [os.environ.get("NVIDIA_API_KEY", "")] + [os.environ.get(f"NVIDIA_API_KEY_{n}", "") for n in range(2, 11)]
    return [k.strip() for k in ks if k and k.strip()]


_MODEL_COOLDOWN = {}          # model -> time until which it is skipped (it timed out or errored on the server side)


def _ascii(text):
    import unicodedata
    return unicodedata.normalize("NFKD", text.replace("‑", "-").replace("–", "-").replace("—", "-")).encode("ascii", "ignore").decode()


def _fit(prompt, limit=790):
    """NVIDIA rejects prompts over 800 characters: cut at a word boundary."""
    p = re.sub(r"\s+", " ", _ascii(prompt)).strip()
    return p if len(p) <= limit else p[:limit].rsplit(" ", 1)[0]


def _nvidia_call(model, body_fn, key, w, h, prompt):
    """One call. Returns (image bytes | None, finishReason). HTTP errors propagate."""
    req = urllib.request.Request("https://ai.api.nvidia.com/v1/genai/" + model, data=json.dumps(body_fn(w, h, 0, prompt)).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json", "Authorization": "Bearer " + key})
    d = json.load(urllib.request.urlopen(req, timeout=int(_cfg().get("nvidia_timeout", 45))))
    art = (d.get("artifacts") or [{}])[0]
    return (base64.b64decode(art["base64"]) if art.get("base64") else None), art.get("finishReason")


def _unfilter(model, body_fn, key, w, h, prompt):
    """NVIDIA's content filter sometimes blocks harmless scenes because of one word (a plain 'gritty' did). Drop one comma/semicolon
    clause at a time from the scene until a variant passes (at most 8 extra calls, ~3 s each). Returns image bytes or None."""
    head, _, scene = prompt.partition("Scene:")
    clauses = [c.strip() for c in re.split(r"[;,.]", scene) if c.strip()]
    for k in range(min(len(clauses), 8)):
        rest = clauses[:k] + clauses[k + 1:]
        if len(rest) < 2:
            break
        raw, why = _nvidia_call(model, body_fn, key, w, h, _fit(f"{head}Scene: " + ", ".join(rest)))
        if raw:
            return raw
    return None


def _nvidia(prompt):
    """Direct NVIDIA call: for each model in order, with each key. A key that is out of credits / rejected moves on to the next key; a
    model that times out or errors on the server side is skipped for 10 minutes (it is overloaded, not the key's fault); a scene the
    content filter blocks is retried with the offending clause removed. Raises NoNvidiaKey when no key is set."""
    keys = nvidia_keys()
    if not keys:
        raise NoNvidiaKey("no NVIDIA key in secrets/image_keys.env")
    prompt, last, dead = _fit(prompt), None, set()
    for model, body_fn in NVIDIA_MODELS:
        if _MODEL_COOLDOWN.get(model, 0) > time.time():
            continue
        for ki, key in enumerate(keys):
            if ki in dead:
                continue
            for (w, h) in ((768, 1344), (1024, 1024)):                    # portrait first; some models only take the square
                try:
                    raw, why = _nvidia_call(model, body_fn, key, w, h, prompt)
                    if raw is None and why == "CONTENT_FILTERED":
                        raw = _unfilter(model, body_fn, key, w, h, prompt)
                    if raw:
                        return raw, "nvidia/" + model.split("/")[-1]
                    last = RuntimeError(f"{model}: no image ({why})")
                    break
                except urllib.error.HTTPError as e:
                    body = e.read().decode(errors="replace")[:140]
                    last = RuntimeError(f"{model}: HTTP {e.code} {body}")
                    if e.code in (401, 402, 403, 429):                      # this key is out of credits / rejected: next key
                        dead.add(ki)
                        break
                    if e.code == 422 and (w, h) != (1024, 1024):            # size not accepted: try the square
                        continue
                    if e.code >= 500:
                        _MODEL_COOLDOWN[model] = time.time() + 600
                    break                                                   # other errors: next model
                except Exception as e:                                      # timeout / network: the MODEL is slow, not this key
                    last = e
                    _MODEL_COOLDOWN[model] = time.time() + 600
                    break
            if _MODEL_COOLDOWN.get(model, 0) > time.time():
                break
    raise RuntimeError(str(last) if last else "no NVIDIA model answered")


def _pollinations(prompt):
    """Pollinations' FLUX straight from their free service (the router only offers its weak `sana` alias). One image per 45 s per
    IP is their limit: a 429 waits that long once. The result carries a small mark in the bottom-right corner: make() crops it."""
    import random, urllib.parse
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt[:1500]) +
           f"?width=768&height=1344&nologo=true&model=flux&seed={random.randint(1, 10 ** 6)}")
    for attempt in range(3):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "clipforge"}), timeout=int(_cfg().get("timeout", 150)))
            data = r.read()
            if len(data) < 5000 or not str(r.headers.get("content-type", "")).startswith("image"):
                raise RuntimeError("no image returned")
            return data, "pollinations/flux"
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code in (402, 429) and attempt < 2:          # "Free limit reached: 1 image every 45 s ... Retry after 25s"
                m = re.search(r"[Rr]etry after (\d+)\s*s", body)
                time.sleep(min(60, int(m.group(1)) + 2) if m else 46)
                continue
            raise RuntimeError(f"HTTP {e.code} {body[:100]}")


# Cloudflare's models share one 10,000-neuron free day (about 10 covers); after them _pollinations() takes over.
MODELS = ["@cf/black-forest-labs/flux-1-schnell", "@cf/black-forest-labs/flux-2-klein-9b", "@cf/black-forest-labs/flux-2-dev",
          "@cf/leonardo/lucid-origin", "@cf/leonardo/phoenix-1.0", "@cf/black-forest-labs/flux-2-klein-4b"]


class ImageQuotaError(RuntimeError):
    pass


FILLER = {"A", "AN", "THE", "IN", "ON", "OF", "TO", "FOR", "AND", "WITH", "AT", "IS", "I", "MY"}


def _lines(text):
    words = (text or "GTA 6").upper().split()[:4]
    while len(words) > 1 and words[-1] in FILLER:       # never end a headline on "IN", "THE", ...
        words.pop()
    half = (len(words) + 1) // 2
    return [" ".join(words[:half]), " ".join(words[half:])] if len(words) > 1 else words


def make(cid, headline=None, scene=None, progress=None):
    """headline / scene override what is drawn; an edited scene is remembered (cover_scene) so the website can show it.
    progress(stage) is told each step: "scene", "draw", "text"."""
    say = progress or (lambda s: None)
    m = store.load(cid)
    d = store.folder(cid)
    dest = d / "thumbnail.jpg"
    tmp = Path(tempfile.mkdtemp())
    used = "ai"
    try:
        if not os.environ.get("FREELLM_API_KEY"):
            raise RuntimeError("no FREELLM_API_KEY")
        if not (scene or "").strip():
            say("scene")
        scene = (scene or "").strip() or _scene(m)            # no scene given = the AI invents a fresh one
        say("draw")
        raw, via = _draw(f"{STYLE} Scene: {scene}.")
        (tmp / "bg.jpg").write_bytes(raw)
        bg = tmp / "bg.jpg"
    except Exception as e:
        if dest.exists() and (isinstance(e, ImageQuotaError) or str(m.get("thumbnail_by", "")) == "cover-ai"):
            raise                     # keep the cover the clip already has (never swap it for a plain frame) and say why
        print("cover: AI background failed, using a video frame:", e)
        used, via, bg = "frame", None, tmp / "bg.jpg"
        subprocess.run([config.FFMPEG, "-y", "-v", "error", "-ss", str(m.get("duration", 20) * 0.4), "-i", str(d / "clip.mp4"),
                        "-frames:v", "1", str(bg)], check=True)
    say("text")
    head = _lines(headline or m.get("thumb_text") or " ".join((m.get("title") or "GTA 6").split()[:3]))
    files = []
    for k, line in enumerate(head):
        f = tmp / f"l{k}.txt"
        f.write_text(line, encoding="utf-8")
        files.append(f)
    font = thumbnails._ff(thumbnails.FONT)
    y0 = 360                                                             # headline sits in the upper-middle, clear of the Shorts/Reels UI
    longest = max(len(x) for x in head)                                   # the Impact-style font is ~0.58 em per capital: fit the
    size = int(max(80, min(170, 960 / (0.6 * max(longest, 1)))))           # longest line inside 960 px so long headlines never run off
    step = int(size * 1.12)
    draw = ",".join(
        f"drawtext=fontfile={font}:textfile={thumbnails._ff(f)}:fontsize={size}:fontcolor=white:borderw={max(8, size // 12)}:bordercolor=black:"
        f"x=(w-text_w)/2:y={y0 + k * step}" for k, f in enumerate(files))
    series = (_cfg().get("series") or "").strip()                    # cover.series in config.yaml: your channel name under the headline
    if series:
        tag = tmp / "tag.txt"
        tag.write_text(series, encoding="utf-8")
        draw += (f",drawtext=fontfile={font}:textfile={thumbnails._ff(tag)}:fontsize=54:fontcolor=white:borderw=6:bordercolor=black:"
                 f"x=(w-text_w)/2:y=h-420")
    cut = "crop=iw:ih*0.93:0:0," if via and "pollinations" in via else ""        # Pollinations puts its mark in the bottom-right corner
    vf = f"{cut}scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,eq=saturation=1.15:contrast=1.05,{draw}"
    subprocess.run([config.FFMPEG, "-y", "-v", "error", "-i", str(bg), "-vf", vf, "-q:v", "2", str(dest)], check=True)
    store.update(cid, thumbnail=True, thumbnail_by="cover-" + used, thumb_v=int(time.time()), thumb_text=" ".join(head),
                 cover_model=via, **({"cover_scene": scene} if used == "ai" else {}))
    return {"id": cid, "by": used, "model": via, "headline": head, "file": str(dest)}


if __name__ == "__main__":
    for c in sys.argv[1:]:
        print(make(c))
