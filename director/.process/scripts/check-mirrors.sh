#!/usr/bin/env bash
# Check that two copies of a project's agent instructions state the same rules. Usage: check-mirrors.sh
# [--substitutions FILE] [REPOSITORY-ROOT]. The mirror pairs come from "mirrors" in .process/project.json; the
# logic is in check_mirrors.py, and the allowed wording differences are in a substitutions file.
exec python3 -I "$(dirname "$0")/check_mirrors.py" "$@"
