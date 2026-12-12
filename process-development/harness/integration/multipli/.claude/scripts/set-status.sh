#!/usr/bin/env bash
# Wrapper (#1831): set-status.sh moved to .process/scripts/; this path stays until the integration PR.
exec "$(dirname "$0")/../../.process/scripts/set-status.sh" "$@"
