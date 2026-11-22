"""Gemini helpers over plain REST (no extra SDK): text judging + image generation ("Nano Banana")."""
import base64, json, os, re, time, urllib.error, urllib.request

BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def key():
    return os.environ.get("AISTUDIOKEY") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def _url(model):
    from . import config
    a = config.load().get("ai", {})
    if a.get("backend") == "vertex":   # bills against Google Cloud credits (incl. free trial)
        loc, proj = a.get("vertex_location", "global"), a["vertex_project"]
        host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
        return f"https://{host}/v1/projects/{proj}/locations/{loc}/publishers/google/models/{model}:generateContent"
    return f"{BASE}/{model}:generateContent"


def _post(model, body, timeout=120, tag="misc"):
    from . import usage
    usage.check()                       # raises BudgetExceeded once the daily cap is hit
    if "aiplatform" in _url(model):         # Vertex wants an explicit role on each content
        for c in body["contents"]:
            c.setdefault("role", "user")
    req = urllib.request.Request(_url(model), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key()})
    r = json.load(urllib.request.urlopen(req, timeout=timeout))
    usage.record(model, r.get("usageMetadata"), tag)
    return r


def _img(b):
    return {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(b).decode()}}


def _freellm_cfg():
    from . import config
    return config.load().get("ai", {}).get("freellm", {})


def _freellm_on(tag, images):
    """Text-only jobs listed in ai.freellm.tags go to the local FreeLLMAPI router (free tiers) first."""
    f = _freellm_cfg()
    return bool(os.environ.get("FREELLM_API_KEY") and f.get("enabled", True)
                and tag in f.get("tags", ["seo", "title", "judge", "research", "agent", "thumb_brief"]))


def _parse_json(txt):
    """First valid JSON object (else array) in a model's reply: tolerates code fences, chatter around it and stray brackets."""
    dec = json.JSONDecoder()
    cands, end = [], 0
    for m in re.finditer(r"[\{\[]", txt):
        if m.start() < end:                  # inside a value we already parsed
            continue
        try:
            val, n = dec.raw_decode(txt[m.start():])
        except ValueError:
            continue
        end = m.start() + n
        cands.append(val)
    for val in cands:                        # prefer a real answer over stray things like "[1]"
        if isinstance(val, dict) or (isinstance(val, list) and val and all(isinstance(x, dict) for x in val)):
            return val
    if not cands:
        raise ValueError("no JSON in model reply")
    return cands[0]


def _freellm_json(prompt, tag, images=None):
    """One JSON answer from FreeLLMAPI (OpenAI-compatible). Retries, because free providers are sometimes busy.
    With images the router itself restricts to vision-capable models."""
    f = _freellm_cfg()
    base = f.get("base_url", "http://localhost:3001/v1").rstrip("/")
    text = prompt + "\n\nReturn ONLY valid JSON. No markdown, no commentary."
    content = text if not images else [{"type": "text", "text": text}] + [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b).decode()}} for b in images]
    body = json.dumps({"model": f.get("vision_model", "auto") if images else f.get("model", "auto"),
                       "temperature": f.get("temperature", 0.7), "max_tokens": f.get("max_tokens", 1500),
                       "messages": [{"role": "user", "content": content}]}).encode()
    last = None
    for _ in range(int(f.get("attempts", 2))):
        try:
            req = urllib.request.Request(base + "/chat/completions", data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["FREELLM_API_KEY"]})
            r = json.load(urllib.request.urlopen(req, timeout=f.get("timeout", 60)))
            txt = re.sub(r"<think>.*?</think>", "", r["choices"][0]["message"]["content"] or "", flags=re.S)
            j = _parse_json(txt)
            try:
                from . import usage
                u = r.get("usage") or {}       # free: priced at $0 in config budget.prices_per_million.freellmapi
                usage.record("freellmapi", {"promptTokenCount": u.get("prompt_tokens", 0),
                                            "candidatesTokenCount": u.get("completion_tokens", 0)}, tag)
            except Exception:
                pass
            return j
        except Exception as e:
            last = e
    raise last


def text_json(model, prompt, images=None, tag="misc", think=None):
    """think: None = model default; "minimal"/"low" = cap hidden reasoning tokens (they are billed as output)."""
    if _freellm_on(tag, images):
        try:
            return _freellm_json(prompt, tag, images)
        except Exception as e:
            if not _freellm_cfg().get("gemini_fallback", True):
                raise RuntimeError(f"FreeLLMAPI failed for '{tag}' (Gemini fallback is off): {str(e)[:150]}") from e
            print(f"FreeLLMAPI failed for '{tag}', falling back to Gemini: {str(e)[:150]}")
    parts = [{"text": prompt}] + [_img(b) for b in (images or [])]
    gc = {"responseMimeType": "application/json"}
    if think:
        gc["thinkingConfig"] = {"thinkingLevel": think}
    for attempt in range(3):                 # Google answers 500/503 when busy: wait and retry
        try:
            try:
                r = _post(model, {"contents": [{"parts": parts}], "generationConfig": gc}, tag=tag)
            except urllib.error.HTTPError as e:
                if not think or e.code != 400:
                    raise
                gc.pop("thinkingConfig")     # model doesn't accept the thinking knob: retry plain
                r = _post(model, {"contents": [{"parts": parts}], "generationConfig": gc}, tag=tag)
            break
        except urllib.error.HTTPError as e:
            if e.code not in (500, 503) or attempt == 2:
                raise
            time.sleep(6 * (attempt + 1))
    return json.loads(r["candidates"][0]["content"]["parts"][0]["text"])


def judge(model, transcript, source_title):
    """Is this clip really about GTA 6, and how clip-worthy is it? Returns dict or None without a key."""
    if not key():
        return None
    p = f"""You curate clips for a GTA 6 YouTube Shorts channel.
Source video: {source_title}
Clip transcript: {transcript[:1500] or '(no speech)'}
Return JSON: {{"relevant": true/false (is it about GTA 6 / its gameplay, trailers, news or leaks),
"viral_score": 0-10 (hook strength, excitement, standalone clarity), "safe": true/false (no slurs, hate, graphic content, doxxing),
"reason": "<=15 words"}}"""
    try:
        return text_json(model, p, tag="judge", think="minimal")
    except Exception:
        return None


def image(model, prompt, refs=None, aspect="9:16", tag="thumbnail"):
    """Returns image bytes from a Gemini image model, optionally conditioned on a reference frame."""
    parts = [{"text": prompt}] + [_img(b) for b in (refs or [])]
    r = _post(model, {"contents": [{"parts": parts}],
                      "generationConfig": {"responseModalities": ["TEXT", "IMAGE"], "imageConfig": {"aspectRatio": aspect}}}, tag=tag)
    for part in r["candidates"][0]["content"]["parts"]:
        d = part.get("inlineData") or part.get("inline_data")
        if d:
            return base64.b64decode(d["data"])
    raise RuntimeError("no image returned")
