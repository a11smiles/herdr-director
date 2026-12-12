#!/usr/bin/env bash
# Validate the instruction pointer and the portable process kit.
exec python3 -I -B "$(dirname "$0")/check_instructions.py" "$@"
