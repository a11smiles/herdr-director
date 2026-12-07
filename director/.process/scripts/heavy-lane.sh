#!/usr/bin/env bash
# Run one heavy command while holding one of the machine-wide slots every session on the machine shares, sandboxed or not.
# Usage: <this script> [--wait <seconds>] [--load] <command> [<argument>...]; --wait defaults to heavyRuns.waitSeconds of
# the project's project.json (1800 when it gives none). With --load, authenticated outer admission atomically holds
# every development slot and runs busy loops (twice the core count) beside the command until it ends. The one reserved
# QA slot remains available. Verified outer descriptors are inherited without taking a second lock pool.
# The slots, the commands it runs (each as an exact argument list, never through a shell), the build properties each
# target may add, the lock pool and the write protection it requires of the checkout's settings are all read from the
# project's project.json; a key it leaves out is skipped, and one line on stderr names what was skipped. Only the lock
# root and the pinned tool are project logic, in the file heavyRuns.projectScript names under .process/project/.
# Exit codes: the command's own (128 + N when signal N ends it, 127 when it can't be started); 2 bad arguments, a
# project.json that can't be used, a command that isn't a listed one, missing write protection, a pinned tool that can't
# be used or a lock folder that can't be used; 3 every slot still held when the wait ran out. Codes 2 and 3 run nothing.
# <this script> stop [--kill] <G> ends a detached heavy run by its workload group G, only when the run ledger records G
# as this session's run: SIGTERM, then up to 10 seconds (STOP_WAIT) for the run to end; exit 0 `stopped <G> (freed
# slot-<k>)` or `already stopped <G>`, 1 when it still holds its slot (naming the ports it keeps; --kill adds SIGKILL
# and a second wait), 2 refused, signaling nothing. It takes no slot and never goes through heavy-lock.
# The logic is in the Python file of the same name beside this one; see its docstring for the lock folder and the holder
# record. -X pycache_prefix=<nowhere> makes Python ignore every __pycache__ in the checkout: it loads a planted .pyc even
# under -B (which only stops writing), and this script runs outside the sandbox.
# It starts through test-slot (every kit test entry point does), so a heavy run holds one of the machine's 3 test-suite
# slots from before it asks for its heavy slot until it ends; the heavy slots and load ceilings above are unchanged.
exec "$(dirname "$0")/test-slot" python3 -I -B -X pycache_prefix=/nonexistent/kit-no-bytecode "$(dirname "$0")/$(basename "$0" .sh | tr - _).py" --project-entry "$@"
