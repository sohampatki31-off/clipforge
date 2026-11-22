"""Start the local FreeLLMAPI router together with ClipForge (only if it is not already running).
Config: ai.freellm.dir = folder where FreeLLMAPI was cloned, ai.freellm.autostart = true/false (default true)."""
import atexit, os, shutil, socket, subprocess, threading, time
from urllib.parse import urlparse
from . import config

_proc = None


def _port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _stop():
    if _proc and _proc.poll() is None:       # npm spawns child processes: kill the whole tree
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(_proc.pid)], capture_output=True)


def _run():
    global _proc
    f = config.load().get("ai", {}).get("freellm", {})
    folder = f.get("dir")
    if not (os.environ.get("FREELLM_API_KEY") and f.get("enabled", True) and f.get("autostart", True) and folder):
        return
    u = urlparse(f.get("base_url", "http://localhost:3001/v1"))
    host, port = u.hostname or "localhost", u.port or 3001
    if host not in ("localhost", "127.0.0.1") or _port_open("127.0.0.1", port):
        return                                # remote router, or already running
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not (npm and os.path.isdir(folder)):
        print(f"FreeLLMAPI not started: npm or folder missing ({folder})")
        return
    log = open(config.DATA / "freellm.log", "ab")
    _proc = subprocess.Popen([npm, "run", "dev"], cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    atexit.register(_stop)
    for _ in range(60):                       # wait up to ~2 minutes for the router to answer
        if _port_open("127.0.0.1", port):
            print("FreeLLMAPI started on port", port)
            return
        time.sleep(2)
    print("FreeLLMAPI did not come up in time; see data/freellm.log")


def start():
    threading.Thread(target=_run, daemon=True).start()
