#!/usr/bin/env bash
# Append one line to the event log (.plans/state-events.log) through state.sh, the writer every other event uses, for
# `director-state stalls --log`.
# Usage: director-log.sh <line>
exec "$(dirname "$0")/state.sh" log "$1"
