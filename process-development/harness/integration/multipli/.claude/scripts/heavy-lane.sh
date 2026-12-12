#!/usr/bin/env bash
# Thin wrapper at the old path (#1832): heavy_lane.py beside this file runs the script moved to
# .process/scripts/heavy-lane.sh, with this project's lock root and pinned dotnet. Usage and behavior: that script's
# header. It stays until the integration PR (#1774) points every caller at the new path.
# <this script> stop [--kill] <G> ends a detached heavy run by its workload group G (#2484): SIGTERM, then up to 10
# seconds (STOP_WAIT) for the run to end; only a run the ledger records as this session's; see that header.
# -X pycache_prefix=<nowhere> makes Python ignore every __pycache__ in the checkout: it loads a planted .pyc even
# under -B (which only stops writing), and this wrapper runs outside the sandbox (#1425).
# It starts through the kit's test-slot (every kit test entry point does), so a heavy run holds one of the machine's 3
# test-suite slots from before it asks for its heavy slot until it ends.
if [[ ${1##*/} == test-environment && ${!#} == .process/project/controlled-bff-pair.sh ]]; then
  exec python3 -I -B -X pycache_prefix=/nonexistent/multipli-no-bytecode "$(dirname "$0")/../../.process/project/pair_control.py" "$@"
fi
exec "$(dirname "$0")/../../.process/scripts/test-slot" python3 -I -B -X pycache_prefix=/nonexistent/multipli-no-bytecode "$(dirname "$0")/heavy_lane.py" "$@"
