#!/usr/bin/env bash
# Fail when a test project holds a test switch the heavy-run wrapper's per-project table doesn't accept.
# Usage: <this script> (no arguments); run it from any folder: it reads the project.json beside this folder.
# The logic is in the Python file of the same name beside this one; see its docstring.
# -X pycache_prefix=<nowhere> makes Python ignore every __pycache__ in the checkout (-B only stops writing them).
exec python3 -I -B -X pycache_prefix=/nonexistent/kit-no-bytecode "$(dirname "$0")/$(basename "$0" .sh | tr - _).py" "$@"
