"""Keep the registered worker image holding the tools the project's checks need.

The image is rebuilt by scripts/worker-image.py from a tool list whose every download is checked against its
published checksum, and is adopted only after its preflight passes inside it. A worker that is already running
keeps the image it started on."""
import fcntl
import importlib.util
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import private_configuration
from .dispatch import Refused

# The replaced images still accepted for workers that started on them.
RETIRED = 8


def builder():
    path = Path(__file__).resolve().parents[1]/"scripts"/"worker-image.py"
    spec = importlib.util.spec_from_file_location("process_worker_image", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def adopt(path, cfg, image):
    """Register the rebuilt image for workers started from now on; False when the registration moved meanwhile."""
    from .registration import write_registration
    with (Path(cfg["cache"]).parent/"registration-lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = private_configuration(Path(path))
        if current.get("workerImage") != cfg["workerImage"] or current.get("project") != cfg["project"]:
            return False
        retired = [cfg["workerImage"], *[old for old in current.get("retiredWorkerImages", []) if old != image]]
        write_registration(Path(path), dict(current, workerImage=image, retiredWorkerImages=retired[:RETIRED]))
        return True


def refresh(path, cfg, *, tools=None, out=None):
    """Build and register a new worker image when the registered one was built for other tools; the new image ID,
    or None when the registered image is current."""
    tools = tools or builder()
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    current, reason = tools.check(cfg["worktree"], cfg["workerImage"])
    if current:
        return None
    say("Worker image: "+reason)
    image = tools.build(cfg["worktree"], cfg["workerImage"], out=lambda text: None)
    if not adopt(path, cfg, image):
        raise Refused("the worker image registration changed while its replacement was built")
    say(f"Worker image: {image} holds the project's tools, passed its preflight and is registered; "
        "workers already running keep "+cfg["workerImage"])
    return image


class WorkerImageWatch:
    """Check the worker image when the broker starts and every ten minutes after. A rebuilt image is registered
    and the broker restarts on it, as it does for a new release."""

    def __init__(self, cfg, path, *, reload_exit, clock=time.monotonic, interval=600, refresh=refresh, pool=None):
        self.cfg, self.path, self.reload_exit = cfg, path, reload_exit
        self.clock, self.interval, self.refresh = clock, interval, refresh
        self.pool = pool or ThreadPoolExecutor(max_workers=1)
        self.future, self.next_at, self.said = None, clock(), None

    def poll(self):
        if self.future:
            if not self.future.done():
                return
            future, self.future = self.future, None
            try:
                adopted = future.result()
            except Exception as error:  # A rebuild that cannot finish leaves the registered image in use.
                text = "Worker image not rebuilt: "+" ".join(str(error).split())[:600]
                if text != self.said:
                    self.said = text
                    print(text, file=sys.stderr, flush=True)
                return
            self.said = None
            if adopted:
                print("Worker image changed; restarting the broker on it", file=sys.stderr, flush=True)
                raise SystemExit(self.reload_exit)
        if self.clock() < self.next_at:
            return
        self.next_at = self.clock()+self.interval
        self.future = self.pool.submit(self.refresh, self.path, self.cfg)

    def close(self):
        self.pool.shutdown(wait=True)
