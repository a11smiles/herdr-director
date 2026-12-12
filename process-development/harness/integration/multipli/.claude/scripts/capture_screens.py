"""Capture a route of the site at 390, 768, 924, 1024 and 1280px from a scratch server (#2476).

Usage: capture-screens.sh <route> [--state <name>] [--out <dir>] [--timeout <seconds>]

Copies the working tree (the git top level of this script's checkout) to its own scratch folder, without `.next`,
`test-results`, `AGENTS.md` and `.git`; starts `next dev` there on a free port it reserves itself; waits until
<route> answers; saves one PNG per width with the repo's Playwright (Chromium) and prints each PNG's path. Whatever
happens, it then stops the server it started, by that server's own process group (never by name), and removes its
scratch folder. The tree is never written: an --out folder inside it is refused.

--state names the screen state captured and is part of each PNG name, `<route-slug>--<state>--<width>.png`; it changes
nothing in the app (the route, for example its query string, chooses the state). The default --out is a new folder
under the scratch location, which is $TMPDIR when that is a directory and the temp folder otherwise.

Port reservation: a port is a candidate (the kernel's choice), then this run takes an exclusive flock on
<scratch location>/capture-screens-ports/<port>.lock, held until the process exits, so two runs never take the same
port; then nothing may be listening on it. A server that exits with EADDRINUSE because an outside process took the
port in between is started again on a new reservation, up to 5 starts.

Exit codes: 0 done; 2 the scratch copy failed; 3 no free port; 4 the server exited or did not answer within
--timeout; 5 Playwright failed; 64 bad usage; 129, 130 and 143 interrupted by SIGHUP, SIGINT and SIGTERM, after
cleanup.

Test seams, read only by main (production leaves them unset): CAPTURE_SCREENS_SERVER_COMMAND, a JSON array with
`{port}` replaced, run in place of `pnpm exec next dev ...`; CAPTURE_SCREENS_CAPTURE_COMMAND, a JSON array with
`{url}`, `{out}`, `{slug}` and `{state}` replaced (--timeout also bounds each width's wait for the root loading
boundary to go, in capture_screens.mjs), run in place of `node capture_screens.mjs ...`;
CAPTURE_SCREENS_PORTS, a comma list of candidate ports tried in order in place of the kernel's choices.

Tests: tests/run_capture_screens.py (stubbed, no node_modules needed, found by preflight.py and run_checks.py) and
tests/integration_capture_screens.py (the real capture_screens.mjs with Chromium; run it by hand after `pnpm install`).
"""
import fcntl
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

WIDTHS = (390, 768, 924, 1024, 1280)
USAGE = "usage: capture-screens.sh <route> [--state <name>] [--out <dir>] [--timeout <seconds>]"
DEFAULT_TIMEOUT = 120
PORT_ATTEMPTS = 20
SERVER_STARTS = 5
POLL_SECONDS = 0.5
PROBE_SECONDS = 2.0
STOP_GRACE_SECONDS = 5
EXCLUDES = (".next", "test-results", "AGENTS.md", ".git")
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Hands a 3xx back as the answer (an HTTPError) instead of following it, so a probe is one request."""

    def redirect_request(self, *args, **kwargs):
        return None


NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects)


class Failure(Exception):
    """An expected failure: the message names the cause and the code is the exit code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Interrupted(Exception):
    """Raised by the signal handlers so the `finally` in main runs."""

    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def scratch_root(env):
    path = env.get("TMPDIR")
    return path if path and os.path.isdir(path) else tempfile.gettempdir()


def parse(argv):
    """(route, state, out, timeout) from the arguments, or a Failure with exit code 64."""
    values, positional, args = {}, [], list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("--state", "--out", "--timeout"):
            if not args or arg in values:
                raise Failure(64, "%s needs one value, given once\n%s" % (arg, USAGE))
            values[arg] = args.pop(0)
        else:
            positional.append(arg)
    if len(positional) != 1 or not re.fullmatch(r"/\S*", positional[0]):
        raise Failure(64, "give one route starting with /\n" + USAGE)
    state = values.get("--state", "default")
    if not re.fullmatch(r"[a-z0-9-]+", state):
        raise Failure(64, "--state must match [a-z0-9-]+\n" + USAGE)
    timeout = values.get("--timeout", str(DEFAULT_TIMEOUT))
    if not re.fullmatch(r"[1-9][0-9]*", timeout):
        raise Failure(64, "--timeout must be a positive whole number of seconds\n" + USAGE)
    return positional[0], state, values.get("--out"), int(timeout)


def slug_of(route):
    return re.sub(r"[^A-Za-z0-9]+", "-", route).strip("-") or "root"


def png_names(slug, state):
    return ["%s--%s--%d.png" % (slug, state, width) for width in WIDTHS]


def tree_root():
    here = os.path.dirname(os.path.abspath(__file__))
    result = subprocess.run(["git", "-C", here, "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        raise Failure(2, "not inside a git working tree: " + result.stderr.strip())
    return os.path.realpath(result.stdout.strip())


def last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


class Ports:
    """Reserves ports: candidates from the list in CAPTURE_SCREENS_PORTS or the kernel, each locked for this run."""

    def __init__(self, env):
        listed = env.get("CAPTURE_SCREENS_PORTS")
        self.lock_dir = os.path.join(scratch_root(env), "capture-screens-ports")
        self.candidates = self._listed(listed) if listed else self._kernel()

    @staticmethod
    def _listed(listed):
        for item in listed.split(","):
            yield int(item)

    @staticmethod
    def _kernel():
        while True:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            yield port

    def reserve(self):
        """(port, open lock file); the lock lasts until the file is closed or the process exits."""
        os.makedirs(self.lock_dir, exist_ok=True)
        last = "no candidate port"
        for _ in range(PORT_ATTEMPTS):
            port = next(self.candidates, None)
            if port is None:
                break
            handle = open(os.path.join(self.lock_dir, "%d.lock" % port), "a")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                last = "port %d is reserved by another run" % port
                continue
            if listening(port):
                handle.close()
                last = "port %d has a listener" % port
                continue
            return port, handle
        raise Failure(3, "no free port: " + last)


def stop_group(process):
    """Stop the process group the process leads: SIGTERM, up to 5 s for the leader, then SIGKILL to the whole group
    whether or not the leader exited, so no member that ignores SIGTERM outlives the run."""
    if process is None:
        return
    signal_group(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass  # the SIGKILL below ends it
    signal_group(process.pid, signal.SIGKILL)
    process.wait()


def signal_group(pgid, sent):
    try:
        os.killpg(pgid, sent)
    except (ProcessLookupError, PermissionError):
        # The group may already be gone: its members exited on their own or on the earlier signal. macOS answers
        # EPERM, not ESRCH, for a group of only exited members; the group is this run's own, never a foreign one.
        pass


class Run:
    """What one run has started, so the `finally` in main can undo exactly that."""

    def __init__(self):
        self.scratch = self.server = self.capture = None
        self.locks = []

    def cleanup(self):
        stop_group(self.capture)
        stop_group(self.server)
        for handle in self.locks:
            handle.close()
        if self.scratch:
            shutil.rmtree(self.scratch, ignore_errors=True)


def say(message):
    print("capture-screens: " + message, file=sys.stderr, flush=True)


def probe(url, timeout):
    """True when the page answers with a status under 500; a redirect counts as the answer, it isn't followed."""
    try:
        with NO_PROXY.open(url, timeout=timeout) as response:
            return response.status < 500
    except urllib.error.HTTPError as error:
        return error.code < 500
    except (OSError, http.client.HTTPException):
        return False


def await_answer(server, log, url, timeout):
    """True once the page answers; False if the server exited with EADDRINUSE; a Failure(4) on any other exit or
    when the deadline passes."""
    deadline = time.monotonic() + timeout
    while True:
        code = server.poll()
        if code is not None:
            log.seek(0)
            text = log.read().decode("utf-8", "replace")
            if "EADDRINUSE" in text:
                return False
            raise Failure(4, "server exited with %d before answering: %s" % (code, last_line(text)))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Failure(4, "server did not answer %s within %d s" % (url, timeout))
        if probe(url, min(PROBE_SECONDS, remaining)) and server.poll() is None:
            # each socket wait is bounded, but a server trickling its answer can outlast the deadline
            if time.monotonic() > deadline:
                raise Failure(4, "server did not answer %s within %d s" % (url, timeout))
            return True
        time.sleep(max(0.0, min(POLL_SECONDS, deadline - time.monotonic())))


def start_server(run, env, port, web):
    seam = env.get("CAPTURE_SCREENS_SERVER_COMMAND")
    command = ([part.replace("{port}", str(port)) for part in json.loads(seam)] if seam else
               ["pnpm", "exec", "next", "dev", "--hostname", "127.0.0.1", "--port", str(port)])
    child_env = dict(env, MOCK_SERVICES="true", BFF_PUBLIC_ORIGIN="http://127.0.0.1:%d" % port)
    log = tempfile.TemporaryFile()
    try:
        run.server = subprocess.Popen(command, cwd=web, env=child_env, stdin=subprocess.DEVNULL, stdout=log,
                                      stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as error:
        raise Failure(4, "server could not start: %s" % error)
    return log


def serve(run, env, ports, web, route, timeout):
    """Start the server on a reserved port until it binds; the URL it answers."""
    for _ in range(SERVER_STARTS):
        port, lock = ports.reserve()
        run.locks.append(lock)
        url = "http://127.0.0.1:%d%s" % (port, route)
        log = start_server(run, env, port, web)
        if await_answer(run.server, log, url, timeout):
            return url
        stop_group(run.server)
        run.locks.remove(lock)
        lock.close()
    raise Failure(3, "no free port: every port tried was taken before the server bound it")


def capture(run, env, scratch, web, url, out, slug, state, timeout):
    seam = env.get("CAPTURE_SCREENS_CAPTURE_COMMAND")
    if seam:
        command = [part.replace("{url}", url).replace("{out}", out).replace("{slug}", slug)
                   .replace("{state}", state) for part in json.loads(seam)]
    else:
        command = ["node", os.path.join(scratch, ".claude", "scripts", "capture_screens.mjs"), url, out, slug, state,
                   web, str(timeout)]
    errors = tempfile.TemporaryFile()
    try:
        run.capture = subprocess.Popen(command, cwd=web, env=dict(env), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=errors, universal_newlines=True,
                                       start_new_session=True)
    except OSError as error:
        raise Failure(5, "Playwright failed: %s" % error)
    for line in run.capture.stdout:
        print(line.rstrip("\n"), flush=True)
    code = run.capture.wait()
    errors.seek(0)
    detail = last_line(errors.read().decode("utf-8", "replace"))
    if code != 0:
        raise Failure(5, "Playwright failed: %s" % (detail or "exit code %d" % code))
    missing = [name for name in png_names(slug, state) if not os.path.isfile(os.path.join(out, name))]
    if missing:
        raise Failure(5, "Playwright failed: no PNG for %s" % ", ".join(missing))


def prepare_out(out, tree, env):
    if out is None:
        return tempfile.mkdtemp(prefix="capture-screens-out-", dir=scratch_root(env))
    real = os.path.realpath(out)
    if real == tree or real.startswith(tree + os.sep):
        raise Failure(64, "--out must be outside the working tree, which a run never writes\n" + USAGE)
    os.makedirs(real, exist_ok=True)
    return real


def copy_tree(tree, scratch):
    command = ["rsync", "-a"] + [arg for name in EXCLUDES for arg in ("--exclude", name)] + [tree + "/", scratch + "/"]
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    except OSError as error:
        raise Failure(2, "scratch copy failed: %s" % error)
    if result.returncode != 0:
        raise Failure(2, "scratch copy failed: " + last_line(result.stderr))


def handler(signum, frame):
    raise Interrupted(signum)


def main(argv, env):
    run, code = Run(), 1
    try:
        for number in SIGNALS:
            signal.signal(number, handler)
        route, state, out, timeout = parse(argv)
        tree = tree_root()
        out = prepare_out(out, tree, env)
        run.scratch = tempfile.mkdtemp(prefix="capture-screens-", dir=scratch_root(env))
        copy_tree(tree, run.scratch)
        web = os.path.join(run.scratch, "web")
        url = serve(run, env, Ports(env), web, route, timeout)
        capture(run, env, run.scratch, web, url, out, slug_of(route), state, timeout)
        code = 0
    except Failure as failure:
        say(str(failure))
        code = failure.code
    except Interrupted as interrupted:
        code = 128 + interrupted.signum
    finally:
        for number in SIGNALS:
            signal.signal(number, signal.SIG_IGN)
        run.cleanup()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
