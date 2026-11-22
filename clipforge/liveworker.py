"""Turn recorded live pieces into clips right away, in a process of its own.
The ClipForge server works through its jobs first-come-first-served, so a live piece would wait behind hours of long-video jobs;
a clip of a stream that is still live is worth far more than one of a stream that ended yesterday. This worker looks at the
recorded pieces (data/live/<stream>/chunk_*.ts, written by the server's recorder), takes the NEWEST unprocessed one first, and runs
the normal ClipForge pipeline on it with the stream's settings from config.yaml (live.streams: asr_language, asr_model, captions,
cam, max_clips) plus the live chat signal. Pieces it has done are marked processed, so the server skips them later.
    python -m clipforge.liveworker            # runs until stopped
    python -m clipforge.liveworker --once     # process what is waiting, then stop"""
import argparse, os, sys, time, traceback
from . import config, live, pipeline, store

FINISHED_AFTER = 20          # seconds since a piece was last written before it counts as complete
MIN_BYTES = 1_000_000


def pending():
    """[(stream entry, chunk path)] for complete, unprocessed pieces of every enabled stream, newest first."""
    out = []
    for s in config.load()["live"].get("streams", []):
        if not s.get("enabled", True):
            continue
        d = config.LIVE / live.slug(s["url"])
        if not d.exists():
            continue
        for f in d.glob("chunk_*.ts"):
            st = f.stat()
            if time.time() - st.st_mtime > FINISHED_AFTER and st.st_size > MIN_BYTES and not store.is_processed(f.resolve()):
                out.append((st.st_mtime, s, f))
    out.sort(key=lambda x: -x[0])
    return [(s, f) for _, s, f in out]


def claim(f, stale=1800):
    """Take a piece for this worker (several workers can run side by side). A lock file left by a worker that died goes stale."""
    lock = f.with_suffix(".lock")
    for _ in range(2):
        try:
            os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > stale:
                    lock.unlink()
                    continue
            except OSError:
                pass
            return False
    return False


def run_one(s, f, log=print):
    opts = {"title": s.get("name") or s["url"], "channel": s.get("channel", "live"), "url": s["url"], "live": True, "agent": bool(s.get("star_agent")), "defer_metadata": True}
    if "asr_language" in s:
        opts["asr_language"] = s["asr_language"]
    for k in ("asr_model", "captions", "cam", "max_clips", "game"):
        if s.get(k) is not None:
            opts[k] = s[k]
    j = pipeline.new_job("file", str(f), **opts)
    t0 = time.time()
    pipeline.process(j)
    pipeline.JOBS.pop(j["id"], None)
    from . import generate                                  # titles + covers of a piece's clips are written in parallel, with retries
    from concurrent.futures import ThreadPoolExecutor

    def finish(cid):
        for attempt in range(3):
            if store.load(cid).get("generated"):
                return True
            try:
                generate.generate_all(cid, force_title=True)
            except Exception as e:
                log(f"   title retry {attempt + 1} for {cid[-6:]}: {str(e)[:90]}")
                time.sleep(10)
        return bool(store.load(cid).get("generated"))
    with ThreadPoolExecutor(max(1, min(3, len(j["clips"])))) as ex:
        done = list(ex.map(finish, j["clips"]))
    log(f"   titles and covers: {sum(done)} of {len(done)} written")
    log(f"{time.strftime('%H:%M:%S')} {f.parent.name[-12:]}/{f.name}: {len(j['clips'])} clips in {(time.time() - t0) / 60:.1f} min")
    return j


def main(once=False):
    orig = pipeline._log

    def say(job, msg):                                   # show every pipeline step as it happens, with the time
        orig(job, msg)
        print(f"   {time.strftime('%H:%M:%S')} {msg}", flush=True)
    pipeline._log = say
    while True:
        todo = pending()
        if not todo:
            if once:
                return
            time.sleep(20)
            continue
        pick = next(((s, f) for s, f in todo if claim(f)), None)
        if pick is None:                                   # every waiting piece is being handled by another worker
            time.sleep(15)
            continue
        s, f = pick
        try:
            run_one(s, f)
        except Exception:
            print(f"failed on {f.name}:", traceback.format_exc()[-400:], flush=True)
            store.mark_processed(f.resolve())            # do not loop on a piece that cannot be processed
        finally:
            f.with_suffix(".lock").unlink(missing_ok=True)
        if once and not pending():
            return


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    sys.stdout.reconfigure(encoding="utf-8")
    main(ap.parse_args().once)
