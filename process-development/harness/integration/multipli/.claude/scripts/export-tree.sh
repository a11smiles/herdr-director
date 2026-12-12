#!/usr/bin/env bash
# Export the tracked files at a commit, optionally overlaid with the working tree's changes, into a scratch folder (#2480).
# Usage: export-tree.sh <commit> [--overlay] [--add <folder>]... [--dest <folder>] [--run dup-check]
# Run in the repository to export. Prints the export's and the manifest's paths. The logic is in export_tree.py; see its
# docstring for the options, the manifest and the exit codes.
exec python3 -I -B "$(dirname "$0")/export_tree.py" "$@"
