"""Run a command that talks to the project's remote again when the connection itself failed.

A refused or dropped connection says nothing about the repository, the pull request or the Task: the same command
succeeds a moment later. Only a failure that outlasts every wait is passed on, and it is passed on as what it is."""
import os
import re
import subprocess
import time


# What git, curl and ssh print when no answer came from the remote at all. A refusal the remote itself gave (a rejected
# push, a missing ref, a permission) matches none of these and is returned at once.
CONNECTION = re.compile(
    r"Failed to connect to|Couldn't connect to server|Could not resolve host|Couldn't resolve host"
    r"|Connection (?:refused|reset|timed out|closed)|Connection was reset|Operation timed out|Network is unreachable"
    r"|kex_exchange_identification|ssh: connect to host|unexpected disconnect|early EOF|the remote end hung up"
    r"|RPC failed|TLS connect error|SSL_ERROR_SYSCALL|SSL connection timeout|Recv failure|Send failure"
    r"|The requested URL returned error: (?:429|5[0-9][0-9])|HTTP (?:429|5[0-9][0-9])|error connecting to"
    r"|dial tcp|i/o timeout|TLS handshake timeout|connection reset by peer|EOF$", re.IGNORECASE | re.MULTILINE)
# Names the GitHub gateway's shared state where the gateway stands in front of `gh` and `git` on PATH. The gateway
# then makes these same tries itself, for every caller, and a second round here would multiply them.
GATEWAY = "PROCESS_GITHUB_GATEWAY"
# Seconds waited before each further try: six tries over thirty seconds.
DELAYS = (1, 2, 4, 8, 15)


def unreachable(stderr):
    """Whether a failed command's error output says the remote was never reached."""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    return isinstance(stderr, str) and bool(CONNECTION.search(stderr))


def run(command, *, delays=DELAYS, timeouts=1, sleep=time.sleep, runner=None, **options):
    """`subprocess.run` of `command`, run again after each wait while it fails without reaching the remote. A
    connection that hangs until the command's own time limit is the same failure; it is tried again `timeouts` times."""
    runner = runner or subprocess.run
    check = options.pop("check", False)
    environment = options.get("env")
    gated = bool((os.environ if environment is None else environment).get(GATEWAY))
    for delay in (*delays, None):
        try:
            done = runner(command, **options)
        except subprocess.TimeoutExpired:
            if delay is None or timeouts < 1:
                raise
            timeouts -= 1
            sleep(delay)
            continue
        if not done.returncode or delay is None or gated or not unreachable(getattr(done, "stderr", None)):
            if check and done.returncode:
                raise subprocess.CalledProcessError(done.returncode, command, getattr(done, "stdout", None),
                                                    getattr(done, "stderr", None))
            return done
        sleep(delay)
