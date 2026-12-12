#!/usr/bin/env bash
# Capture a route at 390, 768, 924, 1024 and 1280px from a scratch server on a free port, printing each PNG path (#2476).
# Usage: capture-screens.sh <route> [--state <name>] [--out <dir>] [--timeout <seconds>]
# It stops only its own server and removes its scratch copy. The logic is in capture_screens.py; see its docstring.
exec python3 -I -B "$(dirname "$0")/capture_screens.py" "$@"
