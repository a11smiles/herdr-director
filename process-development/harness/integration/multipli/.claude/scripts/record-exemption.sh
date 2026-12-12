#!/usr/bin/env bash
# Record a product-owner delivery exemption (PR comment and wiki entry, linked both ways), or verify one (#2334).
# Reached only through the record-exemption skill. Usage: record-exemption.sh record <pr> --quote <text> --received
# "received by HH:MM:SS EST" --source <https url> --line <line> [--line <line>]... | record-exemption.sh verify <pr>
# | record-exemption.sh ask <pr> | record-exemption.sh verify-train <pr>... [--apply --train <name>] [--report <file>].
# Verify-train prints a multi-line result. Exits: 0 all join, 1 bad arguments, 2 any drop, 3 any error.
# The other modes' single-line results and exit codes are in record_exemption.py.
exec python3 -I -B "$(dirname "$0")/record_exemption.py" "$@"
