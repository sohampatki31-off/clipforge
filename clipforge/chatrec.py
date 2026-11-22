"""Record the live chat of YouTube streams through the official API (the chat-downloader library can no longer read YouTube's page).
Each message is stored as {"t": time it was posted (UTC), "m": text}: no author names or ids. Where the chat explodes (messages per
10 seconds) and which words appear at those moments is then analysed by clipforge.chatstudy.
Quota: liveChatMessages.list costs about 5 units a call; we poll every 45-60 s and ask for up to 2000 messages, so one stream is
roughly 400-500 units an hour. Stops by itself when the stream ends, when the YouTube quota runs out, or after --hours.
    python -m clipforge.chatrec <video-id> [<video-id> ...] [--hours 4]"""
import argparse, datetime, json, sys, threading, time
from . import config, youtube

DIR = config.DATA / "chat"


def record(vid, hours, every, log=print):
    DIR.mkdir(parents=True, exist_ok=True)
    out = DIR / f"{vid}.jsonl"
    yt = youtube._yt()
    chat_id = yt.videos().list(part="liveStreamingDetails", id=vid).execute()["items"][0].get("liveStreamingDetails", {}).get("activeLiveChatId")
    if not chat_id:
        log(f"{vid}: no active live chat")
        return 0
    tok, n, calls, end = None, 0, 0, time.time() + hours * 3600
    with out.open("a", encoding="utf-8") as f:
        while time.time() < end:
            try:
                r = yt.liveChatMessages().list(liveChatId=chat_id, part="snippet", maxResults=2000, pageToken=tok).execute()
            except Exception as e:
                msg = str(e)
                if "liveChatEnded" in msg or "liveChatNotFound" in msg:
                    log(f"{vid}: chat ended"); break
                if "quotaExceeded" in msg or "rateLimitExceeded" in msg:
                    log(f"{vid}: YouTube quota is used up, stopping"); break
                log(f"{vid}: {msg[:90]}; retrying"); time.sleep(30); continue
            calls += 1
            for it in r.get("items", []):
                sn = it["snippet"]
                if sn.get("type") == "textMessageEvent" and sn.get("displayMessage"):
                    f.write(json.dumps({"t": sn["publishedAt"], "m": sn["displayMessage"][:300]}, ensure_ascii=False) + "\n")
                    n += 1
            f.flush()
            tok = r.get("nextPageToken") or tok
            if len(r.get("items", [])) >= 1990:                  # a full page: more is waiting, ask again straight away
                continue
            time.sleep(max(every, r.get("pollingIntervalMillis", 5000) / 1000))
    log(f"{vid}: stopped, {n} messages in {calls} calls (about {calls * 5} quota units)")
    return n


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--hours", type=float, default=4)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    ts = [threading.Thread(target=record, args=(v, a.hours, 45 + 15 * i), daemon=False) for i, v in enumerate(a.videos)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
