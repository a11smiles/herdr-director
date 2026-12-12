#!/usr/bin/env python3
"""Project GitHub CLI budget gate. A process can put a private copy named gh before the real gh on PATH. It classifies
each call from argv, refuses it with exit 75 when its GitHub budget is under the floor or blocked, runs mutations one
at a time across sessions, runs the real gh, and logs one line. It stays out of the way: before the real gh starts,
any error of its own runs the real gh with the original argv and prints nothing, but an interrupt isn't an error: it
exits 130 and runs nothing, so a write never runs after Ctrl-C. After it starts, the gate only waits, forwards stderr,
SIGINT and SIGTERM, notes rate-limit text on stderr, and exits with the child's code.

Self-contained on purpose: the installed copy has no repo, so nothing is imported from one. All code, imports
included, sits in the one try below, and every exit is an exec or os._exit, because a SystemExit would reach the
handler and start gh a second time.
"""
try:
    def real_gh():
        """The first executable gh on PATH that isn't this file, or None."""
        import os
        gate = os.path.realpath(__file__)
        for folder in os.get_exec_path():
            path = os.path.join(folder, "gh")
            if os.path.isfile(path) and os.access(path, os.X_OK) and os.path.realpath(path) != gate:
                return path
        return None

    def exec_gh():
        """Become the real gh with the original argv; with none that starts, one line and 127. Never returns. It may
        run before the imports below did, or after one of them failed, so it imports what it uses."""
        import os
        import sys
        gh = real_gh()
        if gh is not None:
            os.environ["GH_GATE_ACTIVE"] = "1"
            try:
                import signal
                # Python ignores both at startup, and exec keeps an ignored signal, unlike subprocess.
                signal.signal(signal.SIGPIPE, signal.SIG_DFL)
                signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
            except KeyboardInterrupt:
                raise
            # Spec item 9: any gate error, BaseException included, still runs real gh.
            except BaseException:
                # The signal reset is best effort, so a failure here falls through to the exec.
                pass
            try:
                os.execv(gh, [gh] + sys.argv[1:])
            except OSError:
                # gh didn't start, so the not-found line and exit 127 below are what's left to do.
                pass
        try:
            os.write(2, b"gh-gate: gh not found\n")
        except OSError:
            # With stderr unusable the line can't be shown, and the exit 127 below still reports the failure.
            pass
        os._exit(127)

    import contextlib
    import datetime
    import fcntl
    import json
    import math
    import os
    import re
    import signal
    import subprocess
    import sys
    import threading
    import time

    FREE = {"auth", "version", "--version", "help", "--help", "completion", "config", "alias", "extension"}
    MUTATIONS = {(noun, verb) for noun in ("issue", "pr")
                 for verb in ("create", "edit", "comment", "close", "reopen", "merge", "review")} | {
        ("project", "item-edit"), ("project", "item-add"), ("label", "create"), ("stack", "submit")}
    WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
    # Every value-taking flag of `gh api` (2.103.3), as `gh api --help` lists them; the ones classify reads have a kind.
    # A typed field is -F: unlike -f, it reads key=@file from that file.
    API_VALUE_FLAGS = {"-X": "method", "--method": "method", "-f": "field", "--raw-field": "field", "-F": "typed",
                       "--field": "typed", "--input": "input", "-H": "", "--header": "", "-q": "", "--jq": "",
                       "-t": "", "--template": "", "-p": "", "--preview": "", "--cache": "", "--hostname": ""}
    API_FIELD_KINDS = ("field", "typed")
    INTERNAL_TIMEOUT = 10  # seconds for any internal child
    LOCK_TIMEOUT = 2  # seconds to keep trying a state lock
    RETRY = 0.05  # seconds between locked()'s tries, as hooks/lib/rows.py
    LOG_LIMIT = 1048576  # bytes at which gh-gate.log rolls over to gh-gate.log.1
    REMAINING_UNKNOWN = "-"  # the log's and the refusal's remaining when no reading is kept
    MAX_AGE = 60  # seconds a reading stays fresh
    TRIP_BLOCK = 60  # seconds a trip blocks its bucket when GitHub gives no reset time
    TRIP_READS = 6  # reads of REST rate_limit after a primary trip on graphql, which reach both counters
    TRIP_READ_LIMIT = 15  # seconds all of those reads get together
    TRIP_TAIL = 64  # bytes of stderr kept between reads, more than the longest trip text
    MUTATION_WAIT = 60  # seconds a mutation waits for the lock, and how long it's told to stay away when that runs out
    MUTATION_GAP = 1  # seconds from the previous mutation's end, GitHub's guidance
    MUTATION_FILE = "mutation.json"  # holds that end, written under the lock
    EXIT_REFUSED = 75  # EX_TEMPFAIL
    RATE_LIMIT_QUERY = "{rateLimit{limit cost used remaining resetAt}}"
    # Measured Nov 6 2026 by rateLimit before and after `gh project item-list 2 --owner DiscipledChurch --format json
    # --limit 1000`, both on the counter resetting 07:48:34Z: remaining 1914 at 02:28:53 EST, 1206 at 02:29:11 EST, so
    # 708 points, which may include other sessions on the same token. The listing ran once.
    ITEM_LIST_COST = 708
    FLOORS = {"rest": 500, "graphql": 2 * ITEM_LIST_COST}
    PRIMARY = re.compile(rb"API rate limit (already )?exceeded")
    SECONDARY = re.compile(rb"secondary rate limit|submitted too quickly")
    # For a file in the state folder: a planted link is refused, and a FIFO fails at once rather than waiting for a peer.
    NO_FOLLOW_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK

    class Timeout(Exception):
        """The lock was still held when locked()'s timeout ran out; the body didn't run."""

    def api_flags(words):
        """The words after `gh api`, read as gh's flag parser reads them: (the path or None, [(kind, value), ...])."""
        path, flags, words = None, [], iter(words)
        for word in words:
            if word.startswith("--"):
                name, equals, value = word.partition("=")
                if name in API_VALUE_FLAGS:
                    flags.append((API_VALUE_FLAGS[name], value if equals else next(words, "")))
            elif word.startswith("-") and word != "-":
                # A short cluster: the first value-taking letter takes the rest of the word, or the next word.
                for index, letter in enumerate(word[1:], 2):
                    if "-" + letter in API_VALUE_FLAGS:
                        value = word[index:]
                        value = value[1:] if value.startswith("=") else value
                        flags.append((API_VALUE_FLAGS["-" + letter], value or next(words, "")))
                        break
            elif path is None:
                path = word
        return path, flags

    def query_may_mutate(kind, value):
        """Whether one flag of `gh api graphql` makes it a mutation. A query that isn't in argv can't be read here, so
        it counts as one: --input, or -F query=@file."""
        if kind == "input" or kind == "typed" and value.startswith("query=@"):
            return True
        return kind in API_FIELD_KINDS and value.startswith("query=") and "mutation" in value

    def classify(args):
        """(bucket, mutation) from argv alone; the bucket is free, rest or graphql."""
        if args[:1] == ["api"]:
            path, flags = api_flags(args[1:])
            if path == "rate_limit":
                return "free", False
            if path == "graphql":
                return "graphql", any(query_may_mutate(kind, value) for kind, value in flags)
            if path is None:
                return "graphql", False
            methods = [value.upper() for kind, value in flags if kind == "method"]
            body = any(kind == "input" or kind in API_FIELD_KINDS for kind, _ in flags)
            method = methods[-1] if methods else None
            return "rest", method in WRITE_METHODS or (body and method != "GET")
        if args[:1] and args[0] in FREE or args[:2] == ["stack", "view"]:
            return "free", False
        return "graphql", tuple(args[:2]) in MUTATIONS

    def state_dir():
        """$GH_GATE_DIR, else gh-gate in the common git folder of the current folder. Git failing raises, which is
        the fail-open path."""
        folder = os.environ.get("GH_GATE_DIR")
        if folder:
            return folder
        done = internal(["git", "rev-parse", "--git-common-dir"])
        return os.path.join(os.getcwd(), os.fsdecode(done.stdout).rstrip("\n"), "gh-gate")

    @contextlib.contextmanager
    def locked(path, timeout, fcntl=fcntl, time=time):
        """Hold the exclusive lock beside the path: restated from rows.locked in .claude/hooks/lib/rows.py, because
        the installed copy has no repo. It tries a non-blocking flock at once, then every RETRY seconds, and raises
        Timeout before yielding once time.monotonic() reaches the start plus timeout."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(os.open(path + ".lock", NO_FOLLOW_APPEND, 0o600), "a") as lock:
            start = time.monotonic()
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= start + timeout:
                        raise Timeout("%s.lock is held by another process" % path)
                    time.sleep(RETRY)
            yield

    def load_state(path):
        """The state file's JSON; {} when there is no file. The caller holds the lock."""
        try:
            with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def read_state(path):
        """load_state under the state lock. A miss raises Timeout."""
        with locked(path, LOCK_TIMEOUT):
            return load_state(path)

    def write_state(path, state):
        """Replace the state file whole. The caller holds the lock."""
        descriptor = os.open(path + ".tmp", NO_FOLLOW_APPEND, 0o600)
        try:
            os.ftruncate(descriptor, 0)  # an interrupted write can leave one behind
            os.write(descriptor, json.dumps(state).encode("ascii"))
        finally:
            os.close(descriptor)
        os.replace(path + ".tmp", path)

    def change_budget(path, bucket, reading=None, blocked_until=None):
        """Save a (remaining, reset) reading or a block, all under one hold of the state lock, and
        drop every passed reading; returns the bucket's state. A block never shortens: a later trip keeps the longer
        one. A miss raises Timeout."""
        with locked(path, LOCK_TIMEOUT):
            state = load_state(path)
            budget = state.setdefault(bucket, {})
            now = time.time()
            readings = {reset: value for reset, value in budget.get("readings", {}).items() if int(reset) > now}
            if reading is not None:
                readings[str(reading[1])] = reading[0]
                budget["checked"] = now
            budget["readings"] = readings
            if blocked_until is not None:
                budget["blocked_until"] = max(blocked_until, budget.get("blocked_until", 0))
            write_state(path, state)
            return budget

    def lowest(budget, now):
        """The kept reading with the fewest remaining, as (remaining, reset), or None. GraphQL has two live counters,
        told apart by their reset time; a reading counts until that time."""
        kept = [(value, int(reset)) for reset, value in budget.get("readings", {}).items() if int(reset) > now]
        return min(kept) if kept else None

    def stale(budget, now, floor):
        """Whether the bucket needs a refresh now: a kept reset time has passed, nothing is kept, the lowest reading
        is under the floor, or the last good reading is over MAX_AGE old."""
        if any(int(reset) <= now for reset in budget.get("readings", {})):
            return True
        kept = lowest(budget, now)
        return kept is None or kept[0] < floor or now - budget.get("checked", 0) > MAX_AGE

    def internal(command, timeout=INTERNAL_TIMEOUT):
        """Run an internal child by item 3's rules; a failure, or a miss of the deadline, raises."""
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True)

    def read_budget(gh, bucket, resource=None, timeout=INTERNAL_TIMEOUT):
        """One fresh (remaining, reset) for the bucket, or None when the read fails, times out or answers anything
        else. An interrupt isn't a failed read. Rest reads core from REST rate_limit, and a named `resource` reads that
        counter from it instead; graphql reads the rateLimit query."""
        try:
            if bucket == "rest" or resource:
                counters = json.loads(internal([gh, "api", "rate_limit"], timeout).stdout)["resources"]
                counter = counters[resource or "core"]
                remaining, reset = counter["remaining"], counter["reset"]
            else:
                query = "query=" + RATE_LIMIT_QUERY
                limit = json.loads(internal([gh, "api", "graphql", "-f", query], timeout).stdout)["data"]["rateLimit"]
                remaining = limit["remaining"]
                reset = int(datetime.datetime.strptime(limit["resetAt"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
            if type(remaining) is not int or type(reset) is not int:
                return None
            return remaining, reset
        except Exception:
            return None

    def refresh(gh, directory, bucket, budget):
        """The bucket's state after a refresh, or `budget` when another process holds the refresh lock. The state
        lock is free during the read. Under the refresh lock the state is read again, because the last holder may
        have just refreshed. A failed read keeps the cached value. Only a miss on the
        refresh lock itself is caught: a state lock miss is a gate error."""
        path = os.path.join(directory, "state.json")
        held = False
        try:
            with locked(os.path.join(directory, "refresh"), 0):
                held = True
                budget = read_state(path).get(bucket, {})
                if stale(budget, time.time(), FLOORS[bucket]):
                    reading = read_budget(gh, bucket)
                    # A failed read saves nothing, but another call can have saved a block during it.
                    budget = (read_state(path).get(bucket, {}) if reading is None
                              else change_budget(path, bucket, reading))
        except Timeout:
            if held:
                raise
        return budget

    def refuse(directory, args, bucket, remaining, until, why=None):
        """One line on stderr, one log line and exit 75; never returns and never sleeps. The refusal stands if either
        write fails: a gate error here must not run gh. `why` replaces the budget words."""
        line = "gh-gate: GitHub %s %s until %s; retry then.\n" % (
            bucket, why or "budget %s under floor %d" % (remaining, FLOORS[bucket]),
            time.strftime("%H:%M:%S %Z", time.localtime(math.ceil(until))))
        try:
            os.write(2, line.encode("utf-8", "replace"))
        except OSError:
            # With stderr unusable the line can't be shown, and the exit 75 below still reports the refusal.
            pass
        try:
            write_log(directory, args, bucket, EXIT_REFUSED, remaining, True)
        except Exception:
            # A lost log line is all this costs: the refusal stands, and failing open here would run gh.
            pass
        os._exit(EXIT_REFUSED)

    def check_budget(gh, args, directory, bucket):
        """Refuses the call, or returns the remaining to log. A blocked call reads nothing, and the block is checked
        after a refresh too, because another call can trip during the read; free calls are never gated."""
        budget = read_state(os.path.join(directory, "state.json")).get(bucket, {})
        if bucket == "free":
            return REMAINING_UNKNOWN
        now = time.time()
        if stale(budget, now, FLOORS[bucket]) and now >= budget.get("blocked_until", 0):
            budget = refresh(gh, directory, bucket, budget)
            now = time.time()
        if now < budget.get("blocked_until", 0):
            kept = lowest(budget, now)
            refuse(directory, args, bucket, kept[0] if kept else REMAINING_UNKNOWN, budget["blocked_until"],
                   "blocked after a limit trip")
        kept = lowest(budget, now)
        if kept is None:
            return REMAINING_UNKNOWN
        if kept[0] < FLOORS[bucket]:
            refuse(directory, args, bucket, kept[0], kept[1])
        return kept[0]

    def send(chunk):
        """Write to our stderr: a reader that fell behind is waited for, one that left is ignored, since the child
        must still be drained."""
        while chunk:
            try:
                chunk = chunk[os.write(2, chunk):]
            except BlockingIOError:
                time.sleep(RETRY)
            except OSError:
                return

    def drain(pipe, tripped):
        """Forward the child's stderr to ours until EOF, adding each trip pattern seen to `tripped`. TRIP_TAIL carries
        text split across two reads."""
        tail = b""
        try:
            while True:
                chunk = os.read(pipe.fileno(), 65536)
                if not chunk:
                    return
                send(chunk)
                window = tail + chunk
                for pattern in (PRIMARY, SECONDARY):
                    if pattern.search(window):
                        tripped.add(pattern)
                tail = window[-TRIP_TAIL:]
        except BaseException:
            # Spec item 9: once the child has started, any later error is swallowed, and this thread's would print.
            pass

    def trip_block(gh, path):
        """The block after a primary trip on graphql: the reset of the lowest kept reading if that's under the floor,
        else TRIP_BLOCK seconds from now. A rateLimit query can land on the live counter, and a read on the exhausted
        one can fail, so it reads REST rate_limit up to TRIP_READS times, within TRIP_READ_LIMIT seconds in all, saving
        each reading: the two counters alternate. These reads aren't calls: no log line, no budget refusal."""
        deadline = time.monotonic() + TRIP_READ_LIMIT
        for _ in range(TRIP_READS):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            reading = read_budget(gh, "graphql", resource="graphql", timeout=min(INTERNAL_TIMEOUT, left))
            if reading is not None:
                change_budget(path, "graphql", reading)
        now = time.time()
        kept = lowest(read_state(path).get("graphql", {}), now)
        return kept[1] if kept and kept[0] < FLOORS["graphql"] else now + TRIP_BLOCK

    def record_trip(gh, directory, bucket, tripped):
        """Block the bucket: primary text wins, by trip_block on graphql; on rest, until the reset time of a single
        read, or TRIP_BLOCK seconds if that read fails. Secondary text blocks for TRIP_BLOCK seconds."""
        path = os.path.join(directory, "state.json")
        if PRIMARY in tripped and bucket == "graphql":
            change_budget(path, bucket, None, trip_block(gh, path))
            return
        reading = read_budget(gh, bucket) if PRIMARY in tripped else None
        until = reading[1] if reading else time.time() + TRIP_BLOCK
        change_budget(path, bucket, reading, until)

    def write_log(directory, args, bucket, code, remaining=REMAINING_UNKNOWN, refused=False):
        """Append one line, as one write to an O_APPEND file so that concurrent calls don't interleave. The words are
        argv's first two, or `api` and the bucket for `gh api`, whose path can be private; nothing else from argv."""
        path = os.path.join(directory, "gh-gate.log")
        try:
            if os.path.getsize(path) >= LOG_LIMIT:
                os.replace(path, path + ".1")
        except FileNotFoundError:
            # With no log yet there's nothing to roll over, and the append below creates it.
            pass
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                           "words": ["api", bucket] if args[:1] == ["api"] else args[:2], "bucket": bucket,
                           "remaining": remaining, "exit": code, "refused": refused})
        descriptor = os.open(path, NO_FOLLOW_APPEND, 0o600)
        try:
            os.write(descriptor, (line + "\n").encode("ascii"))
        finally:
            os.close(descriptor)

    def wait_gap(directory):
        """Sleep what is left of MUTATION_GAP after the previous mutation's end; the caller holds the mutation lock.
        It sleeps MUTATION_GAP at most, so a clock set back can't stall every mutation."""
        elapsed = time.time() - load_state(os.path.join(directory, MUTATION_FILE)).get("ended", 0)
        if elapsed < MUTATION_GAP:
            time.sleep(min(MUTATION_GAP, MUTATION_GAP - elapsed))

    def serialize(gh, args, directory, bucket, remaining):
        """Run a mutation alone, under a lock that only the gate holds, so a killed gate frees it: every open here is
        close-on-exec, so the child doesn't keep it. Never returns: supervise ends the process, and that frees the
        lock. Only locked() raises Timeout here."""
        try:
            with locked(os.path.join(directory, "mutation"), MUTATION_WAIT):
                wait_gap(directory)
                supervise(gh, args, directory, bucket, remaining, True)
        except Timeout:
            refuse(directory, args, bucket, remaining, time.time() + MUTATION_WAIT,
                   "mutation lock held past %d s" % MUTATION_WAIT)

    def supervise(gh, args, directory, bucket, remaining=REMAINING_UNKNOWN, mutation=False):
        """Run real gh with everything inherited and exit with its code, or 128+N if signal N killed it. Past Popen
        nothing may reach the fail-open handler, so a signal never raises here and every later error is swallowed.
        The handlers go in before Popen, so a signal can't raise between the child's start and this frame seeing it."""
        child = None
        pending = []

        def forward(signum, frame):
            if child is None:
                pending.append(signum)
                return
            try:
                child.send_signal(signum)
            # Spec item 9: once the child has started, any later error is swallowed, here a failed forward.
            except BaseException:
                # A lost forward leaves nothing to do here: the gate still waits below for the child's code.
                pass

        signal.signal(signal.SIGINT, forward)
        signal.signal(signal.SIGTERM, forward)
        if pending:
            os._exit(128 + pending[0])
        capture = bucket != "free" and not os.isatty(2)
        # The caller's inherited descriptors, a `<(...)` file among them, must reach gh; the gate's own are
        # non-inheritable, so close_fds=False passes only the caller's.
        child = subprocess.Popen([gh] + args, close_fds=False, **({"stderr": subprocess.PIPE} if capture else {}))
        while pending:
            forward(pending.pop(), None)
        tripped = set()
        pump = None
        if capture:
            try:
                pump = threading.Thread(target=drain, args=(child.stderr, tripped), daemon=True)
                pump.start()
            except BaseException:
                drain(child.stderr, tripped)
        while True:
            try:
                status = child.wait()
                break
            # Spec item 9: once the child has started, any later error is swallowed, and the wait goes on for its code.
            except BaseException:
                # The loop's next pass waits again, because the gate can only exit with the child's code.
                pass
        code = 128 - status if status < 0 else status
        try:
            if mutation:
                write_state(os.path.join(directory, MUTATION_FILE), {"ended": time.time()})
        # Spec item 9: once the child has started, any later error is swallowed: a failed save keeps the child's code.
        except BaseException:
            pass
        try:
            if capture:
                if pump.is_alive():
                    pump.join(INTERNAL_TIMEOUT)  # a grandchild can hold stderr open past the child's end
                if tripped:
                    record_trip(gh, directory, bucket, tripped)
        # Spec item 9: once the child has started, any later error is swallowed: a failed save keeps the child's code.
        except BaseException:
            # A lost block is all this costs, and the log line and exit below still run.
            pass
        try:
            write_log(directory, args, bucket, code, remaining)
        # Spec item 9: once the child has started, any later error is swallowed: a log failure keeps the child's code.
        except BaseException:
            # A lost log line is all this costs, and the exit below still gives the child's code.
            pass
        os._exit(code)

    def main():
        args = sys.argv[1:]
        gh = real_gh()
        if gh is None or "GH_GATE_ACTIVE" in os.environ:
            exec_gh()
        os.environ["GH_GATE_ACTIVE"] = "1"
        bucket, mutation = classify(args)
        directory = state_dir()
        remaining = check_budget(gh, args, directory, bucket)
        if mutation:
            serialize(gh, args, directory, bucket, remaining)
        supervise(gh, args, directory, bucket, remaining)

    if __name__ == "__main__":
        main()
except KeyboardInterrupt:
    import os
    os._exit(130)
# Spec item 9: any gate error before the child starts, BaseException included, execs real gh with the original argv.
except BaseException:
    try:
        exec_gh()
    except KeyboardInterrupt:
        import os
        os._exit(130)
