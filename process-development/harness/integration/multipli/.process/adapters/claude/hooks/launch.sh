#!/usr/bin/env bash
# Shared hook launcher (#460, TD-18): `launch.sh <hook> block|open` runs `python3 -I -B <dir>/<hook>.py` on the hook's
# stdin, where <dir> is this file's folder. -I ignores PYTHONPATH and the user site; -B writes no __pycache__.
# - block (refusing guards): the core's exit 0 or 2 passes through with its stdout and stderr. python3 missing, a
#   missing core not on PENDING, or any other core exit refuses: exit 2, no stdout, and a fixed line on stderr (after
#   the core's own stderr).
# - open (reply-times, registry-retire): always exits 0, because exit 2 on Stop keeps the session running. A core
#   exit 0 passes its stdout through unchanged (its stderr is dropped); any failure prints only
#   {"systemMessage": "<hook> hook failed; check skipped"}.
# Checks run in this order: arguments, python3 (as brief-checked.sh), missing core. A valid <hook> fully matches
# [a-z][a-z-]*; a bad one is shown as launch.sh. A core is missing only when it has no directory entry; a missing core
# passes silently only when <hook> is on PENDING (its core comes in a later task).
# The core's stdout is passed through as text: NUL bytes are dropped (hook output is JSON, which can't hold one).

# Empty, a leading "-", or any character but a-z and "-". The letters are listed, not a range, so the locale can't
# widen the set.
valid_name() {
    case $1 in
        '' | -* | *[!abcdefghijklmnopqrstuvwxyz-]*) return 1 ;;
    esac
}

skip() {
    printf '{"systemMessage": "%s hook failed; check skipped"}\n' "$hook"
    exit 0
}

refuse() {
    printf '%s hook: %s; blocking\n' "$hook" "$1" >&2
    exit 2
}

fail() {
    [ "$policy" = open ] && skip
    refuse "$1"
}

hook=launch.sh
valid=no
valid_name "${1-}" && valid=yes
[ "$valid" = yes ] && hook=$1
if [ "${2-}" = open ]; then
    policy=open
    { [ "$#" -eq 2 ] && [ "$valid" = yes ]; } || skip
else
    policy=block
    { [ "$#" -eq 2 ] && [ "$valid" = yes ] && [ "$2" = block ]; } || refuse "bad arguments (launch.sh <hook> block|open)"
fi

command -v python3 >/dev/null 2>&1 || fail "python3 not found"

core="$(dirname "$0")/$hook.py"
if [ ! -e "$core" ] && [ ! -L "$core" ]; then
    case $hook in
        registry-retire) exit 0 ;;
    esac
    fail "$hook.py not found"
fi

# The x keeps the core's trailing newlines, which command substitution would strip.
if [ "$policy" = open ]; then
    out=$(python3 -I -B "$core" 2>/dev/null; status=$?; printf x; exit "$status") || skip
    printf '%s' "${out%x}"
    exit 0
fi
out=$(python3 -I -B "$core"; status=$?; printf x; exit "$status")
status=$?
case $status in
    0 | 2)
        printf '%s' "${out%x}"
        exit "$status"
        ;;
esac
refuse "check failed (exit $status)"
