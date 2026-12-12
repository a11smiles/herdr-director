#!/usr/bin/env bash
# Report at session start whether Docker is up, the approved SQL servers are running, the Homebrew jscpd is the one
# in use, the installed gh gate matches .claude/scripts/gh_gate.py, local main matches origin/main after a fetch,
# origin/main matches the last merged stack top (read with `gh pr list`, and listing any difference), and the hook
# and script runners and the certificate-creating LocalDevelopmentHttpTests pass on origin/main. A task's worktree also
# needs a Codex-approved plan record (#2321): `plan-review gate` runs for the task given by --task, the issue branch or
# a differing plan record, and its refusal is printed as a FAIL plan line.
# Usage: preflight.sh [--task <n>]. It prints one PASS or FAIL line per check, a failing stack top with indented
# lists under it. The only changes it makes are
# `docker start` on an approved SQL server's container when that container is exited, one `git fetch origin main`
# (which updates origin/main, never local main), and a temporary detached worktree of origin/main, with that test's
# build output, removed afterward: it never creates, removes or changes a container, never starts or stops Docker,
# never runs jscpd, never pushes, pulls or changes a branch and never asks the user. The logic is in preflight.py;
# see its docstring for the checks and the exit codes.
exec python3 -I -B "$(dirname "$0")/preflight.py" "$@"
