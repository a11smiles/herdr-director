#!/usr/bin/env bash
# Create an issue in the registered repository, add it to the configured board with a Status, and read
# every field back.
# Usage: new-issue.sh <title> <body-file> <Todo|Planned|Asked> --kind <Feature|Requirement|Task|Bug|Question>
#   --milestone <title> --label <name> [--label <name>]... [--parent <n>] [--blocked-by <n>]... [--tasks <n>]
# The body comes from the file only, never stdin ("-"). The first three arguments are positionals; the options follow.
# --kind (case-sensitive) is the issue type. A Bug also gets the `bug` label and a Question the `question` label
#, once each, whether or not you pass them. A Question is filed only with Asked, and Asked only for a Question.
# --parent is required for a Task, Requirement or Question and refused for a Feature or Bug (the hierarchy rule).
# --parent and each --blocked-by are plain issue numbers of the registered repository (a URL, another repository or a
# comma list is refused), open issues, not pull requests; repeat --blocked-by for each blocker. Every --label must exist
# and --milestone must be an open milestone. The iteration is computed, never supplied: any --iteration option is
# refused, naming the rule that only a Task of a Requirement under work is placed in the current iteration.
# The current iteration is the one whose dates contain today (a date in none is refused). Rules, first match
# wins: a Task or Question takes its parent's iteration (the backlog when the parent has none), but when that is the
# current iteration only a Task whose parent is a Requirement is placed in it and anything else is refused (
# exit 2, naming the rule, before the create); a Feature goes to the
# backlog; a Bug goes to current + 2; a Requirement labeled stream:security goes to current + 1, one labeled debt to
# current + 3 (stream:security wins), one whose parent is a Feature to the Feature's iteration when it is after the
# current one (else current + 1; the backlog when the Feature has none), any other to current + 2.
# A result that is past the last defined iteration goes to the backlog.
# Capacity applies to every Bug and Requirement: an iteration holds the Requirement cap (`tracker.iterationRequirementCap`,
# kit default 15) in open Requirements and Bugs and the Task cap (`tracker.iterationTaskCap`, kit default 150) in open
# Tasks, each the project's own value in .process/project.json, else the owner's broker configuration on this machine
# (`"tracker": {"iterationRequirementCap": N, "iterationTaskCap": N}` in ~/.process/brokers/<id>.json), else the kit's
# default. Only open work counts (not closed and not Done); a Feature or Question never does. The issue goes to the
# first iteration at or after its target with room for itself and all its Tasks (--tasks <n>, default 1, refused above
# the Task cap), else the backlog, printing each count (e.g. MVP3 Requirements 15/15, Tasks 3/150 full). --tasks is
# the caller's count, so the cap is planning margin, not a guarantee; the product owner may place more by hand.
# A Task or Question is never refused for capacity.
# A Feature follows its furthest Requirement: its Iteration is set to the latest of its Requirements' after each is
# placed, decided from a fresh read of the Feature and repeated (at most 3 reads) while it or its furthest Requirement
# changes; the Feature's Questions then follow its iteration and each is read back. A write to the current iteration
# stops the Feature step with exit 3, naming the rule and the created Requirement. The issue's own labels govern.
# Blockers stay in their boundary: a Task is blocked only by a Task under the same Requirement, a Requirement only by a
# Requirement under the same Feature; any other blocker is refused (exit 2) with the allowed form and the fix
# `remove --blocked-by <n>`. A Requirement whose blockers are Requirements of another Feature is created with no blockers; the
# script blocks Feature A by Feature B (as edit-issue.sh blocked-by does) and prints each removal and link. When a
# Requirement or Feature depends on one in a later iteration (or the backlog) nothing is moved: the script prints
# `Needed move (product owner, by hand on the project): ...` naming both issues and the move. Going forward only: no
# existing blocker is audited or fixed.
# The body is checked against its kind's template, .process/templates/<kind>-issue.md: each section on its
# `Required sections:` line must be a `### <Section>` heading of the body, else it refuses (exit 2, before any gh call)
# naming the missing section. A Task's criteria must be unticked `- [ ] n. Given..., when..., then...` lines followed
# by the template's ticking paragraph word for word, and its `Lane:` line must stand on its own with Trivial, Standard
# or High first, as delivery-check.sh reads it (exactly one such line).
# Steps: refuse any wrong input before creating anything; look up the project's Status IDs; compute the iteration and
# print `Iteration: <title or none (backlog)> (rule: <rule>)`; run gh issue create with the
# type, labels, milestone, parent and blockers; print `Created #<n>: <url>`; set the Status as set-status.sh does (its
# Question rule included, then adding the issue to the project) and print `#<n> Status: <Status>`; set the Iteration; then
# read every field back in one query and print `#<n> <Field>: <value>` for Type, Labels, Parent, Blocked-by, Project,
# Iteration, Milestone, Body (`matches the body file`, else its length in characters). A field that is empty or
# different exits 3 naming the field and the issue. Sections out of the template's order, and required sections left
# empty, are refused (exit 2). The valid kinds are those with a template; any other --kind is refused listing them.
# Several issues in one run: new-issue.sh --many <file>, exactly two arguments. The file is UTF-8 JSON, a non-empty array
# of argument lists, each the arguments of one single run; a --parent value @k names the k-th issue filed earlier in the
# run. Every entry is checked first (a refusal is printed with `entry k: `), then each is filed as a single run prints,
# sharing the project IDs and the Iteration field. The file may be {"lookups": {"project": ..., "iterationField": ...},
# "entries": [...]}. The project lookup is reused and the Iteration field is read once to verify the supplied calendar.
# A mismatch exits 2 before any entry is checked against GitHub or created, naming the iteration and the rule. The run
# stops at the first entry that exits other than 0. A rate limit
# (gh's exit 75 or its text) ends a single or --many run at once with exit 75.
# Done is refused: only the user sets it. Ready and Not Ready are refused: only Codex sets them. Answered is refused: only
# the product owner sets it. Any other Status, Resolved included, prints the usage.
# Never rerun it after a `Created` line: edit the fields it names on the issue; set-status.sh finishes only the Status.
# The logic is in new_issue.py; see new_issue.py's docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/new_issue.py" "$@"
