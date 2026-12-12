#!/usr/bin/env bash
# Integration entry point: compare harness adapters using the kit engine and its configured substitutions.
exec bash "$(dirname "$0")/../../.process/scripts/check-mirrors.sh" "$@"
