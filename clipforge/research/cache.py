"""Atomic JSON helpers, a tiny cross-process lock (the CLI and the server may both write) and the API response cache."""
import contextlib, hashlib, json, os, time
from pathlib import Path
import clipforge.research as research      # DIR is read at call time so tests can point it at a temp folder


def _p(path):
    return Path(path)


def read_json(path, default=None):
    try:
        return json.loads(_p(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, obj):
    """Write to a temp file, then swap it in: a crash never leaves a half-written file."""
    p = _p(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def append_jsonl(path, obj):
    p = _p(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


@contextlib.contextmanager
def locked(path, timeout=10.0, stale=30.0):
    lock = _p(str(path) + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    end = time.time() + timeout
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > stale:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.time() > end:
                raise TimeoutError(f"could not lock {path}")
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def cache_key(endpoint, params):
    canon = json.dumps({"e": endpoint, "p": params}, sort_keys=True, default=str)
    return f"{endpoint}-{hashlib.sha1(canon.encode()).hexdigest()[:16]}"


class Cache:
    """data/research/cache/<endpoint>-<hash>.json = {at, endpoint, params, response}. TTL is per lookup."""

    def __init__(self, root=None):
        self.root = _p(root) if root else research.DIR / "cache"

    def path(self, endpoint, params):
        return self.root / (cache_key(endpoint, params) + ".json")

    def get(self, endpoint, params, ttl_hours):
        d = read_json(self.path(endpoint, params))
        if d and time.time() - d.get("at", 0) < ttl_hours * 3600:
            return d["response"]
        return None

    def put(self, endpoint, params, response):
        p = self.path(endpoint, params)
        write_json(p, {"at": time.time(), "endpoint": endpoint, "params": params, "response": response})
        return p
