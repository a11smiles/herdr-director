#!/usr/bin/env bash
# Print the project's In Progress issues with their last status change, branch commit and comment times, as the JSON
# `director-state stalls --activity` reads, from GitHub GraphQL: one request per page of In Progress project items,
# then one aliased request for every issue's own `issue-<n>-` branches, and more for the issues with further pages.
# Usage: director-activity.sh
# Exit codes: 0 done; 1 the request failed or returned something unexpected; 75 the gh gate refused a call. The logic is in director_activity.py.
exec python3 -I -B "$(dirname "$0")/director_activity.py" "$@"
