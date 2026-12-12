#!/usr/bin/env bash
# Check that each delivery exemption comment of a PR links to a complete wiki entry that links back (#2333).
# Usage: exemption-wiki-check.sh <pr-number> [--comments <url>...].
# With --comments, the check is scoped to those URLs. The logic and exit codes are in exemption_wiki_check.py.
exec python3 -I -B "$(dirname "$0")/exemption_wiki_check.py" "$@"
