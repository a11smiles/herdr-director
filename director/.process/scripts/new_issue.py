"""Create an issue in the registered repository, add it to the configured project board with a Status, and read
every field back. Run through new-issue.sh.

Arguments: `<title> <body-file> <Todo|Planned|Asked>`, always the first three whatever they start with, then
`--kind <Feature|Requirement|Task|Bug|Question> --milestone <title> --label <name> [--label <name>]... [--parent <n>]
[--blocked-by <n>]... [--tasks <n>]` (USAGE). The kind is case-sensitive and becomes the issue type; a Bug also gets the `bug` label
and a Question the `question` label, whether or not it is supplied, once each (an automatic label doesn't
satisfy the required --label, and every label must exist in the repository). --milestone is an open milestone's title.
--parent is required for a Task, Requirement or Question and refused for a Feature or Bug (the hierarchy rule); the
parent and each --blocked-by (repeated, never a comma list) are plain issue numbers of the registered repository, open
issues that aren't pull requests, a URL or another repository is refused, a blocker isn't repeated or the parent. The
iteration is computed, never supplied: any `--iteration*` option, in any case, is refused, naming the
rule that only a Task of a Requirement under work is placed in the current iteration.
The current iteration is the one of the project's Iteration field whose dates contain today (the machine's local
calendar date; its start day is inside, its end day is not); a date in none is refused naming it, before the create,
whenever a rule needs the current iteration. iteration_for(kind, labels, parent, ordered, day, counts, caps, tasks) reads
nothing and returns (the iteration title or None for the backlog, the rule); its rules, first match wins: a Task or
Question takes its Parent's iteration, whatever the parent's kind (the backlog when it has none), never refused for
capacity, except that when the parent's iteration is the current one a Task whose parent is not a Requirement is
refused naming the rule, before the create (a Question is not work, so it follows its parent there too: a Task under
work must be able to ask; a day in no iteration has no current iteration, so the parent's iteration stands then); a Feature goes to the backlog (only the product owner
assigns it an iteration); a Bug goes to current + 2; a Requirement labeled `stream:security` goes to current + 1
(even with `debt`); one labeled `debt` goes to current + 3; one whose parent is a Feature goes to the Feature's
iteration when it is after the current one, else to current + 1 (nothing but a Task of a Requirement is added to the current
iteration), and to the backlog when the Feature has none; any other
Requirement (a general application one) goes to current + 2. The capacity rule applies to every Bug and Requirement
(every agent filing path ends in this script, so none can place around it): two caps of OPEN work, the Requirement cap
(`tracker.iterationRequirementCap`, kit default 15; a Bug counts as a Requirement) and the Task cap
(`tracker.iterationTaskCap`, kit default 150), each the project file's own value, else the owner's broker configuration
on this machine (`"tracker": {...}` of ~/.process/brokers/<id>.json, passed to everything a serving broker starts in
PROCESS_ITERATION_LIMITS), else the kit's default, and each checked against project.schema.json by iteration_caps
before anything is created: an integer, at least 1. They are counted as the open Requirements and Bugs and the open
Tasks assigned to the iteration, one that is neither closed nor in the done status (tracker.doneStatus, any case); a
Feature, a Question and finished work never count. The counts are read once from project 2's items at placement time
when an iteration is considered (a failed read is exit 3); the issue goes to the first iteration at or after its
target where open Requirements + 1 is within the Requirement cap and open Tasks + its Tasks is within the Task cap
(else the iteration is full), else to the backlog; the rule prints each iteration considered with both counts and both
caps and the Task count; a Task or Question is never refused for capacity (no count is read). `--tasks <n>` is the Tasks the Requirement or Bug will hold (a plain positive integer, once, default 1; refused
for a Feature, Task or Question), and more than the Task cap is refused naming both numbers. `--tasks` is the caller's
count; later Tasks inherit the Requirement's iteration whether or not they fit, so the cap is planning margin, not a
guarantee. The issue's own labels govern, never its parent's or grandparent's. An offset
past the last defined iteration, completed ones counted, goes to the backlog and the rule says so. A Requirement or
Bug of more than 10 Tasks is refused, and so is a Task under a Bug that already holds 10 (a Requirement's count is the
broker's, create-task); the limit binds what an agent files: an existing Requirement or Bug that holds more is never
split. The parent (its Type
and Iteration, one read_back) and the Iteration field (one read, with each iteration's start date and duration) are read
before the create, and a failed read is exit 3, never none. A Feature follows its furthest Requirement: after a
Requirement of a Feature is created, set and read back with an iteration, one paged read of the Feature's sub-issues
finds the Feature's own Iteration and its Requirements' and Questions' iterations (the new Requirement with the
computed iteration). The Feature's Iteration is set to the latest by position in the Iteration field when that read
shows it differs (never the value read before the create), counting the new Requirement at the iteration that read
shows for it (its computed placement only when the read lacks it or shows it with no iteration). A Feature with no item
on project 2 is never set or added (that would leave it with no Status): the step is exit 3 naming the Feature, the
Requirement and its URL and the furthest iteration, to add the Feature to the project, set its Status and its Iteration,
move its Questions with it and read each back. The step then reads again and repeats while the Feature or
its furthest Requirement has changed, at most 3 reads in all, and the Feature is printed as `#<feature> Iteration:
<title> (rule: ...)`, ending `; unchanged` when the first read already matched. Each of the Feature's Questions with
another iteration is then set to the Feature's, read back and printed as `#<question> Iteration: <title> (rule: ...)`
(a Requirement's own Questions don't follow). Before either write, the Feature step checks the target against the
project's calendar. A current-iteration target stops the step with exit 3, naming the rule and the created Requirement
. A Question is a sub-issue whose type is tracker.questions.type or that has
the labels.question label (set_status.is_question). Every sub-issue is identified by its repository and number: one of
another repository is set and read back there and printed as `owner/name#n`, and a Requirement of another repository
counts toward the furthest iteration. A Question that is not on project 2 is never added to it: the other Questions
are settled first and then the step is exit 3 naming it, to add it to the project, set its Status to Asked, Answered or
Resolved and its Iteration to the Feature's, and read both back. A failure of that step is exit 3 naming the Feature or
the Question, the Requirement and its URL, to set the Iteration by hand.

Blockers stay inside their boundary, checked before the create from reads of each blocker and of each blocker's
parent (a failed read is exit 3): a Task is blocked only by a Task under the same Requirement, and a Requirement only
by a Requirement under the same Feature; any other blocker is refused (exit 2, nothing created) with `--blocked-by <b>
is a <kind> under <parent or no parent>; a <kind> is blocked only by a <kind> under the same <Requirement|Feature>
(#<p>): remove --blocked-by <b>`, or, when the new issue's parent is not a Requirement (Task) or Feature (Requirement),
`...; the <kind>'s parent #<p> is a <kind>, not a <Requirement|Feature>, so it takes no blocker: remove --blocked-by
<b>`. A Requirement of Feature A with a blocker that is a Requirement of another Feature B is created with no blockers
at all (a same-Feature blocker given with it is removed too); the script prints a line for each removed `--blocked-by`
and `The new Requirement is created with no blockers` before the create, and after the read-back blocks Feature A by
Feature B with edit_issue.link (`#A is blocked by #B`, or `#A is already blocked by #B`). A failed link is exit 3 naming
the new issue and each `edit-issue.sh blocked-by <A> <B>` still to run. Any other exit after the Created line (a
partial create, a Status refusal or failure, a failed Iteration set or read-back, a read-back that differs) makes no
link and names each one still to add the same way, on stderr after its own lines. A dependent with an iteration (the new Requirement, or Feature A) whose blocker is in a later iteration or the
backlog moves nothing: after the create the script prints `Needed move (product owner, by hand on the project): #<d>
(<kind>, <iteration>) is blocked by #<b> (<kind>, <iteration or backlog>): move ...` naming both issues and the move
(exit 0). Only the new issue, and Feature A's link, are written; no existing blocker is audited or fixed.

The Status is Todo, Planned or Asked only (case-sensitive, as set-status.sh); start-task.sh and set-status.sh change
it afterward. Asked files a Question, and a Question is filed only with Asked. Done, Ready, Not Ready and Answered, in
any case, print set_status's refusal and exit 2 whatever other arguments are present or missing; any other Status
(Resolved included), a wrong argument count, a blank title, a body file of "-", an unknown option or an option without
its value prints the usage and exits 1. The body file is read once as UTF-8, only to refuse a missing, unreadable,
directory or non-UTF-8 file; its path is passed on to gh. None of these makes a gh call.

The body is then checked against its kind's template, `.process/templates/<kind>-issue.md` (feature-, requirement-,
task-, bug- or question-issue.md): every section on the template's `Required sections:` line must be a `### <Section>`
heading of the body (headings in a code fence, backtick or tilde and closed only by a run of the same character at least
as long, or in an HTML comment don't count), else `new-issue: body is missing section "### <Section>"`
and the usage are printed and the exit is 2, before any gh call. A Task's Acceptance criteria must also be unticked
`- [ ] <n>. Given ..., when ..., then ...` lines numbered from 1, followed by the ticking paragraph of task-issue.md
word for word, and it must hold exactly one Lane line on its own that delivery_check.py's LANE reads (`- Lane:
Standard`: the bullet is optional, text after the name is allowed) with Trivial, Standard or High as the lane name,
else `new-issue: body must have exactly one Lane line on its own, with the lane name first: "- Lane:
Trivial|Standard|High"` (exit 2). The body's sections must also follow the template's order (those the template lists; others are left
out of the comparison), else `new-issue: body section "### <Section>" is out of order; the template's order is <list>`
(exit 2), and a template section may not appear twice in a row, else `new-issue: body section "### <Section>" appears
more than once` (exit 2). A required section that is present but empty (blank, only HTML comments, or entirely `<...>` placeholders,
nested brackets balanced; an inline `<T>` in real text is not one) is refused as `new-issue: body section "### <Section>" is empty`, with no
exception (a section that may be empty is not listed as required). The read-back includes the Body: it is printed as `#<n> Body: matches the body file` when GitHub's body equals
the file's (line ends as \n, no whitespace at either end), else as its length in characters, and a differing body exits 3
naming Body. The valid kinds are the kinds that have a template file in .process/templates/ (kinds()): any other --kind
is refused as `--kind <kind> is not one of <the kinds that have a template>`, and the usage printed beside a refusal or
a malformed command line (usage(), from USAGE) lists those kinds as the --kind values.

Order of the checks, none making a gh call: a `--iteration*` option (exit 2), the Status refusals (exit 2), a malformed
command line (exit 1), then a missing or invalid input, each printed as `new-issue: <input> <reason>` and the usage
(exit 2): --kind, the kind and Status rule, --milestone, --label, --parent (the hierarchy rule, then its form),
--tasks (its form and kind, then, for a Requirement or Bug, the cap and --tasks against it),
--blocked-by, a repeated --kind, --milestone or --parent naming the option. Then validate_remote reads, with one
batched GraphQL query using aliases (set_status.graphql; never a REST read), the repository's labels (each by name),
its open milestones (further pages with a milestone-only query when the first has no exact title), the parent and each
blocker, and refuses (exit 2) the first, in that order, that doesn't exist, isn't open or is a pull request, naming it.
A NOT_FOUND on the parent's or a blocker's alias is that refusal; any other error is a failure (exit 3). Nothing has
been created by any refusal.

Then, in order: set_status.status_ids reads the project's Status IDs (so a missing project, scope, field or option
fails before any issue exists; the project query and the Iteration field are each read once per run); the parent is
read (read_back) and the Iteration field, the iteration is computed, and `Iteration: <title or none (backlog)> (rule: <rule>)` is printed and flushed; `gh issue
create --repo <registered-repository> --title <title> --body-file <path> --type <kind> --milestone <title> --label
<name>... [--parent <n>] [--blocked-by <n>]...` creates the issue, whose number
comes only from a full match of the URL it prints; `Created #<n>: <url>` is printed and flushed; then
set_status.set_status reads the new issue as GitHub shows it and applies set-status.sh's Question rule
(question_refusal), adds the issue to project 2, sets the Status and reads it back, and prints `#<n> Status: <Status>`;
the Iteration is set with a GraphQL mutation (never gh project item-edit) when one is expected; read_back(number) then
returns every field from one GraphQL query as a dict, printing nothing, and `#<n> <Field>: <value>` is printed for Type,
Labels, Parent, Blocked-by, Project, Iteration (`none (backlog)` for none) and Milestone. compare(expected, actual)
returns [(field, expected, actual)] for each field that is empty or different (labels and blockers as sets; an expected
none matches only none); each is printed as `new-issue: #<n> (<url>) <Field> is <actual>, expected <expected>`, then
a line naming the fields to edit on the issue, because set-status.sh finishes only the Status. read_back and compare
are reused by the other filing scripts. gh sets the type, parent and blockers after it creates the issue and
prints the URL last: a create that fails, or prints something other than one issue URL, exits 3 saying an issue with the
title may exist (check the repository before retrying), and one that prints the URL and exits nonzero is read back with
every field not as asked named, unless that exit is a rate limit: then the Created line is printed and the run exits 75
with no further gh call. There is no retry or sleep. The issue is never closed, deleted or edited on any path.

Exit codes: 0 created, added to project 2, set and read back with every field as asked; 1 a malformed command line or
an unreadable body file (no gh call); 2 refused (a supplied iteration, Done, Ready, Not Ready or Answered, or a missing
or invalid input, all before anything is created; or, after the Created line, the Question rule, with the issue left
open and off the project); 3 a gh call failed or returned unexpected output, the printed URL isn't an issue in
the registered repository, or a field read back differs (after creation, the line names the issue and what to do with
it: finish the Status with set-status.sh, or edit the fields named on the issue; never rerun new-issue.sh); 75 a
rate limit (gh's exit 75 or its rate-limit text, as set_status.rate_limited classifies it): the run ends at once,
after its `new-issue: <line>` (naming, after a Created line, the issue and what to finish), with no further gh call and
no later entry of a --many run; 129, 130 or 143 a SIGHUP, SIGINT or SIGTERM (set_status.install_interrupt, installed
before main runs) ended it on one line, `new-issue: interrupted by <signal>`, after the running gh's whole process group
was stopped, so no gh outlives the run.

Several issues in one run: `new-issue.sh --many <file>`, exactly two arguments (MANY_USAGE). The file is UTF-8 JSON, a
non-empty array of argument lists, each list the arguments of one single run (`<title> <body-file> <status> --kind ...`).
A `--parent` value `@k` names the k-th issue (from 1) filed earlier in the same run; any other `@` form, or a forward or
self reference, is refused. The file may instead be a JSON object `{"lookups": {"project": <P>, "iterationField": <I>},
"entries": [...]}`: <P> is the projectV2 answer of set_status.PROJECT_QUERY (`id`, `field.id`, `field.options[]`
with `id` and `name`) and <I> the `field` answer of ITERATION_QUERY (`id`, `configuration.iterations[]` and
`configuration.completedIterations[]`, each with `id`, `title`, `startDate` and `duration`); a bad or missing lookup
prints MANY_USAGE and `new-issue: --many lookups.<key> <reason>` (exit 1, no gh call). The project lookup is reused.
The run reads the project's Iteration field once and compares the IDs, titles, start dates and durations of its
iterations, including completed ones, to the supplied lookup. A mismatch is exit 2 naming the first differing
iteration and the placement rule, before any entry is checked against GitHub or created. A match uses the project's
field for all entries. Every entry is checked locally first (as a single run, each refusal printed with `entry k: `
before it and the same exit code) before any gh call; then the entries are filed in order, each as a single run
prints (same lines), sharing one lookup of the project IDs and one of the Iteration field. Each `@k` becomes the number
of the issue entry k created and is then checked like any --parent (validate_remote, read_back). The run stops at the
first entry whose exit code isn't 0 and exits with that code, printing nothing for later entries. A malformed file
prints MANY_USAGE, exit 1.
"""
import collections
import datetime
import json
import os
import re
import shlex
import sys
import subprocess
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from train_project import effective_project
# python3 -I leaves this folder off sys.path.
import importlib.util  # noqa: E402
import edit_issue  # noqa: E402  (link)
import set_status  # noqa: E402  (gh, Failure, REFUSALS, REPOSITORY, status_ids, set_status and reported)
import state  # noqa: E402  (read_source and UsageError)

def load_limits():
    """runtime/iteration_limits.py, loaded by its path (a script imports no package): the one place that says where an
    iteration limit comes from."""
    found = importlib.util.spec_from_file_location("iteration_limits", Path(__file__).resolve().parents[1] / "runtime/iteration_limits.py")
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


limits = load_limits()

if __name__ == "__main__":  # an importer (baseline-bugs.py, the tests) keeps its own signals
    set_status.install_interrupt("new-issue")

USAGE = ("usage: new-issue.sh <title> <body-file> <Todo|Planned|Asked> --kind <%s>"
         " --milestone <title> --label <name> [--label <name>]... [--parent <n>] [--blocked-by <n>]..."
         " [--tasks <n>] (the iteration is computed, never supplied; a parent and each blocker is a plain issue number"
         " of the registered repository; --tasks is the number of Tasks the new issue will hold, default 1)")
SETTABLE = ("Todo", "Planned", "Asked")
# The folder of the per-kind body templates (tests point it at a copy), and each kind's file in it.
KIT = Path(__file__).resolve().parents[1]


def argv_for(*parts):
    """[interpreter..., path, *args] for a kit script (see launch_argv.py): a `#!` file is never exec'd, so the process
    started is not one with a shebang history (a macOS kernel leak)."""
    import runpy
    return runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "launch_argv.py"))["argv_for"](*parts)
TEMPLATES = str(KIT / "templates")
TEMPLATE_FILES = {"Feature": "feature-issue.md", "Requirement": "requirement-issue.md", "Task": "task-issue.md",
                  "Bug": "bug-issue.md", "Question": "question-issue.md"}


def kinds():
    """The valid kinds, in the order of TEMPLATE_FILES: those whose template file exists in TEMPLATES."""
    return tuple(kind for kind, name in TEMPLATE_FILES.items() if os.path.isfile(os.path.join(TEMPLATES, name)))


def usage():
    """The usage text, with the kinds that have a template as the --kind values."""
    return USAGE % "|".join(kinds())


LANES = ("Trivial", "Standard", "High")
LANE_RULE = ('body must have exactly one Lane line on its own, with the lane name first: '
             '"- Lane: Trivial|Standard|High"')
TICKING = ("body must end the acceptance criteria with the ticking paragraph of .process/templates/task-issue.md, "
           "word for word")
PARENTED = ("Requirement", "Task", "Question")  # the kinds that need a parent; Feature and Bug have none
TYPE_LABELS = {"Bug": "bug", "Question": set_status.QUESTION_LABEL}
OPTIONS = ("--kind", "--milestone", "--label", "--parent", "--blocked-by", "--tasks")
ITERATION = ("%s: the iteration is computed from the kind, labels and parent, never supplied; only the product owner "
             "sets one by hand on the project; nothing but a Task of a Requirement under work is placed "
             "in the current iteration")
NOT_PLAIN = ("%s %s is not a plain issue number of " + set_status.REPOSITORY
             + " (a URL, another repository or any other form is refused)")
CREATED = "Created #%d: %s"
# After a failed create (or output that isn't one issue URL) an issue may exist with no number to read back.
MAY_EXIST = "; an issue titled %r may exist: check the repository before retrying, and do not rerun until you have"
# After the Created line: set-status.sh finishes only the Status; every other field is edited on the issue.
CHECK = "check %s on the issue (set-status.sh finishes only the Status) and never rerun new-issue.sh after a Created line"
DIFFERS = ("new-issue: #%d (%s) was created and left open; edit %s on the issue (set-status.sh finishes only the Status)"
           " and never rerun new-issue.sh after a Created line")
ISSUE_URL = re.compile(r"https://github\.com/%s/issues/([1-9][0-9]*)" % re.escape(set_status.REPOSITORY))
# The errors from gh output of the wrong shape that set_status.main reports as unexpected (set_status.py:362-363).
UNEXPECTED = (KeyError, IndexError, TypeError, StopIteration)
# The fields read_back returns, in the order they are printed (Status first by set_status, which prints it itself).
FIELDS = ("Type", "Labels", "Parent", "Blocked-by", "Project", "Iteration", "Milestone", "Body", "Status")
PROJECT_OWNER_SELECTION = "project { number owner { ... on %s { login } } }" % (
    "User" if set_status.OWNER_FIELD == "user" else "Organization")
# What the read-back selects of an issue (the Status and Iteration field names are variables, never literals);
# baseline-bugs.py embeds it under aliases in its own batched queries.
ISSUE_SELECTION = """issueType { name }
    labels(first: 100) { nodes { name } }
    milestone { title }
    body
    parent { number repository { nameWithOwner } }
    blockedBy(first: 100) { nodes { number } }
    projectItems(first: 100) { nodes {
      %s
      status: fieldValueByName(name: $statusField) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      iteration: fieldValueByName(name: $iterationField) { ... on ProjectV2ItemFieldIterationValue { title } }
    } }""" % PROJECT_OWNER_SELECTION
ISSUE_QUERY = """query($owner: String!, $name: String!, $number: Int!, $statusField: String!, $iterationField: String!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    %s
  } }
}""" % ISSUE_SELECTION
# What the Iteration-field read selects of projectV2 (embedded by baseline-bugs.py as ISSUE_SELECTION is).
ITERATION_SELECTION = """field(name: $iterationField) { ... on ProjectV2IterationField {
      id configuration { iterations { id title startDate duration }
                         completedIterations { id title startDate duration } } } }"""
ITERATION_QUERY = """query($owner: String!, $number: Int!, $iterationField: String!) {
  %s(login: $owner) { projectV2(number: $number) {
    %s
  } }
}""" % (set_status.OWNER_FIELD, ITERATION_SELECTION)
CAPPED = ("Requirement", "Bug")  # the kinds the capacity rule places; a Task or Question is never refused for capacity
CAP_KEY = "tracker.iterationTaskCap"  # the per-iteration Task cap, in .process/project.json
REQUIREMENT_CAP_KEY = "tracker.iterationRequirementCap"  # the per-iteration cap of open Requirements and Bugs
Caps = collections.namedtuple("Caps", "requirements tasks")  # the two limits an iteration holds, of open work
Held = collections.namedtuple("Held", "requirements tasks")  # the open Requirements (and Bugs) and open Tasks of one iteration
TASKS = re.compile(r"[1-9][0-9]{0,8}")
TASK_LIMIT = 10  # the most Tasks an agent files under one Requirement or Bug; the product owner may add more by hand
NO_ROOM = "backlog, no iteration at or after it has room"
FEATURE_STEP = "a Feature's iteration is its furthest Requirement's"
QUESTION_STEP = "a Question's iteration is its parent's"
# The refusal of a Task whose parent is in the current iteration and is not a Requirement.
CURRENT_ONLY = ("%s of #%d: the parent's iteration %s is the current iteration; nothing but a Task of a Requirement "
                "under work is placed in it, only the product owner adds anything else")
QUESTION_STATUSES = "Asked, Answered or Resolved"  # the Status a Question holds on the project (.process/workflows/questions.md)
FEATURE_ATTEMPTS = 3  # the most reads the Feature step makes of a Feature before it gives up (another run keeps changing it)
SUB_ISSUES_QUERY = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    projectItems(first: 100) { nodes {
      id
      %s
      iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title } }
    } }
    subIssues(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes {
      number
      repository { nameWithOwner }
      issueType { name }
      labels(first: 100) { nodes { name } }
      projectItems(first: 100) { nodes {
        id
        %s
        iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title } }
      } }
    } }
  } }
}""" % (PROJECT_OWNER_SELECTION, PROJECT_OWNER_SELECTION)
TASK_COUNT_QUERY = """query($owner: String!, $number: Int!, $iterationField: String!, $statusField: String!, $after: String) {
  %s(login: $owner) { projectV2(number: $number) {
    items(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes {
      iteration: fieldValueByName(name: $iterationField) { ... on ProjectV2ItemFieldIterationValue { title } }
      status: fieldValueByName(name: $statusField) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      content { ... on Issue { state issueType { name } } }
    } }
  } }
}""" % set_status.OWNER_FIELD
SET_ITERATION = """mutation($project: ID!, $item: ID!, $field: ID!, $iteration: String!) {
  updateProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item, fieldId: $field,
    value: {iterationId: $iteration}}) { projectV2Item { id } }
}"""

Spec = collections.namedtuple("Spec", "title body_file status kind milestone labels parent blockers body tasks cap")
# An issue as the placement and boundary rules see it: its number, its Type (a kind), its project Iteration (a title or
# None), its Parent's number (or None) and its Blocked-by numbers.
Parent = collections.namedtuple("Parent", "number kind iteration parent blockers question_targets", defaults=(None, (), ()))
# What plan_iteration decides before the create: the iteration (or None), the rule, the IDs to set it with (or None), the
# project's iterations in order and the Feature step (a Follow, or None).
Plan = collections.namedtuple("Plan", "iteration rule target ordered follow")
# The Feature step's inputs: the Feature's number and iteration, the project's ordered iterations and its Iteration field.
Follow = collections.namedtuple("Follow", "number iteration ordered field")
# What one read of a Feature shows: its own Iteration and its item's ID on project 2 (None: it has no item there), and
# the Child of each of its Requirements and of its Questions.
Children = collections.namedtuple("Children", "iteration requirements questions item")
# One sub-issue of a Feature: its repository (owner/name), number, Iteration on project 2 (or None) and its item's ID on
# project 2 (None when it isn't on the project).
Child = collections.namedtuple("Child", "repository number iteration item")
# The kind of the parent a Task or a Requirement's blockers must share: a Task's under one Requirement, a
# Requirement's under one Feature.
BOUNDARY = {"Task": "Requirement", "Requirement": "Feature"}
NO_BLOCKERS = "The new Requirement is created with no blockers"
def link_advice(issue, blocker):
    command = shlex.join(["bash", str(KIT / "scripts/edit-issue.sh"), "blocked-by", str(issue), str(blocker)])
    return "add the link with " + command
MOVE = ("Needed move (product owner, by hand on the project): #%d (%s, %s) is blocked by #%d (%s, %s): move %s")


class Malformed(Exception):
    """A malformed command line: the usage is printed and the exit code is 1."""


class Refusal(Exception):
    """A missing or invalid input or a broken rule, named in the message: it is printed with the usage, exit code 2."""

class IdentifierRefusal(Refusal):
    """A decimal outside the public identifier grammar has a one-line diagnostic."""


FENCE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")  # a fence's opening run: backticks (no backtick after) or tildes


def comment_start(text):
    """The index of the first `<!--` that opens a comment, or -1: one in a code span (a backtick run up to the next
    run of the same length; a run with no match is literal text) or escaped by a backslash is literal text."""
    at = 0
    while at < len(text):
        if text[at] == "\\":
            at += 2
        elif text[at] == "`":
            ticks = len(text[at:]) - len(text[at:].lstrip("`"))
            closer = re.compile(r"(?<!`)`{%d}(?!`)" % ticks).search(text, at + ticks)
            at = closer.end() if closer else at + ticks
        elif text.startswith("<!--", at):
            return at
        else:
            at += 1
    return -1


def advance(line, fence, comment):
    """The (fence, comment) state after a line. A fence is the (character, length) of its opening run and is closed by a
    line of only that character, at least as long; outside a fence an HTML comment runs from a `<!--` (see
    comment_start) to `-->`, over lines, except that `<!-->` and `<!--->` are comments of their own, closed at once,
    and a fence can't open inside one."""
    if fence:
        char, length = fence
        return (None if re.fullmatch(r" {0,3}%s{%d,}[ \t]*" % (re.escape(char), length), line) else fence), comment
    opener = None if comment else FENCE.match(line)
    if opener:
        return (opener.group(1)[0], len(opener.group(1))), comment
    return None, strip_comments(line, comment)[1]


def strip_comments(line, comment):
    """(the line's text outside HTML comments, whether a comment is still open at its end) when a comment is open at
    its start or not; the one reading of comments that sections() and is_empty() share."""
    kept, rest = [], line
    while True:
        at = rest.find("-->") if comment else comment_start(rest)
        if at < 0:
            if not comment:
                kept.append(rest)
            return "".join(kept), comment
        if comment:
            rest, comment = rest[at + 3:], False
        else:
            kept.append(rest[:at])
            rest = rest[at + 4:]
            empty = re.match(r"-?>", rest)  # `<!-->` and `<!--->` are whole comments
            rest, comment = rest[empty.end():] if empty else rest, not empty


def sections(text):
    """[(heading, content)] for each `### ` heading of the text outside a code fence and an HTML comment, in order;
    content is the text up to the next such heading (a comment a heading sits in stays whole in its section)."""
    found, fence, comment = [], None, False
    for line in text.splitlines():
        if not fence and not comment and line.startswith("### "):
            found.append((line[4:].strip(), []))
        elif found:
            found[-1][1].append(line)
        fence, comment = advance(line, fence, comment)
    return [(heading, "\n".join(lines)) for heading, lines in found]


def paragraphs(content):
    """The blank-line separated paragraphs of the content, each as its non-blank lines."""
    found = [[]]
    for line in content.splitlines():
        if line.strip():
            found[-1].append(line.strip())
        elif found[-1]:
            found.append([])
    return [lines for lines in found if lines]


Template = collections.namedtuple("Template", "fenced required")


def read_template(kind):
    """The kind's template from TEMPLATES: the fenced markdown block (every section, in order), the sections on its
    `Required sections:` line."""
    with open(os.path.join(TEMPLATES, TEMPLATE_FILES[kind]), encoding="utf-8") as f:
        text = f.read()
    label, required = "Required sections:", []
    for line in text.splitlines():
        if line.startswith(label):
            required = [name.strip() for name in line[len(label):].split(";") if name.strip()]
    return Template(text.split("```markdown\n", 1)[1].split("\n```", 1)[0], required)


def ticking_paragraph():
    """The paragraph that follows the criteria in the Task template, whitespace collapsed."""
    fenced = read_template("Task").fenced
    return " ".join(paragraphs(dict(sections(fenced))["Acceptance criteria"])[-1])


def check_task_criteria(text):
    """Refuse a Task body whose Acceptance criteria aren't numbered unticked `- [ ] n. Given ..., when ..., then ...`
    lines (n counting from 1) followed by the Task template's ticking paragraph, word for word."""
    content = next(content for heading, content in sections(text) if heading == "Acceptance criteria")
    blocks = paragraphs(content)
    closing = blocks.pop() if blocks and not blocks[-1][0].startswith("- ") else None
    criteria = [line for block in blocks for line in block]
    for number in range(1, max(len(criteria), 1) + 1):
        line = criteria[number - 1] if number <= len(criteria) else ""
        if not re.fullmatch(r"- \[ \] %d\. (?i:given) .+, when .+, then .+" % number, line):
            raise Refusal('body criterion %d must be "- [ ] %d. Given ..., when ..., then ..."' % (number, number))
    if closing is None or " ".join(closing) != ticking_paragraph():
        raise Refusal(TICKING)


def check_task_lane(text):
    """Refuse a Task body without exactly one Lane line that delivery_check's LANE reads, with Trivial, Standard or
    High as the lane name (a bullet is optional and text after the name is allowed, as LANE allows)."""
    import delivery_check  # only a Task has a lane; the check that reads it is loaded when one is built
    lanes = delivery_check.LANE.findall(text)
    if len(lanes) != 1 or lanes[0] not in LANES:
        raise Refusal(LANE_RULE)


def check_required(template, present):
    """Refuse the first section on the template's `Required sections:` line that isn't among the body's headings."""
    for name in template.required:
        if name not in present:
            raise Refusal('body is missing section "### %s"' % name)


def check_order(template, present):
    """Refuse the first body section that comes after a section the template puts later, or that repeats the section
    just before it (a later repeat is also out of order); sections the template doesn't list are left out of the
    comparison."""
    names = [heading for heading, _ in sections(template.fenced)]
    latest = -1
    for heading in (heading for heading in present if heading in names):
        if names.index(heading) == latest:
            raise Refusal('body section "### %s" appears more than once' % heading)
        if names.index(heading) < latest:
            raise Refusal('body section "### %s" is out of order; the template\'s order is %s'
                          % (heading, ", ".join(names)))
        latest = names.index(heading)


def only_placeholders(text):
    """Whether the text is nothing but one or more balanced `<...>` groups (nested ones included) and whitespace."""
    depth = 0
    for char in text:
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
            if depth < 0:
                return False
        elif depth == 0 and not char.isspace():
            return False
    return depth == 0 and "<" in text


def is_empty(content):
    """Whether a section's content is empty: blank, only HTML comments, or entirely one or more `<...>` placeholders
    (the whole trimmed content, nested brackets balanced; an inline `<T>` in real text is not one)."""
    kept, comment = [], False
    for line in content.splitlines():
        visible, comment = strip_comments(line, comment)
        kept.append(visible)
    trimmed = "\n".join(kept).strip()
    return not trimmed or only_placeholders(trimmed)


def check_empty(template, text):
    """Refuse the first required section whose content is empty."""
    for heading, content in sections(text):
        if heading in template.required and is_empty(content):
            raise Refusal('body section "### %s" is empty' % heading)


def check_body(kind, text):
    """Refuse a body that breaks its kind's template rules; nothing has been created: a required section missing, the
    sections out of the template's order, a required section empty, then a Task's criteria."""
    refusal = train_merge_refusal(kind, text)
    if refusal:
        raise Refusal(refusal)
    template, present = read_template(kind), [heading for heading, _ in sections(text)]
    check_required(template, present)
    check_order(template, present)
    check_empty(template, text)
    if kind == "Task":
        check_task_criteria(text)
        check_task_lane(text)


def single(found, option):
    """The value of an option that may be given once, or None when it is not given."""
    if len(found[option]) > 1:
        raise Refusal("%s is given more than once" % option)
    return found[option][0] if found[option] else None


def plain_number(option, value):
    """The issue number a plain ASCII decimal value is; any other form (zero, a sign, a space, a comma list, another
    repository, a URL) is a Refusal naming the option and the value."""
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        if len(value) > 9 and value.isdecimal() or any(c.isdigit() and not c.isascii() for c in value):
            raise IdentifierRefusal("%s requires at most nine ASCII digits" % option)
        raise Refusal(NOT_PLAIN % (option, value))
    return int(value)


def check_kind(found):
    kind = single(found, "--kind")
    if kind is None:
        raise Refusal("--kind is required")
    if kind not in kinds():
        raise Refusal("--kind %s is not one of %s" % (kind, ", ".join(kinds())))
    return kind


def check_status(kind, status):
    """A Question is filed only with Asked, and Asked only for a Question (the rule set_status applies after the create,
    here before it)."""
    if kind == "Question" and status != "Asked":
        raise Refusal("--kind Question is filed only with the status Asked")
    if status == "Asked" and kind != "Question":
        raise Refusal("the status Asked is for --kind Question only")


def check_milestone(found):
    milestone = single(found, "--milestone")
    if milestone is None:
        raise Refusal("--milestone is required")
    return milestone


def check_labels(kind, found):
    """The supplied labels (at least one) and the kind's own label, without repeats, in order."""
    if not found["--label"]:
        raise Refusal("--label is required (at least one)")
    return list(dict.fromkeys(found["--label"] + ([TYPE_LABELS[kind]] if kind in TYPE_LABELS else [])))


def check_parent(kind, found):
    """The parent's number, or None; the hierarchy rule: a Task, Requirement or Question has a parent, a Feature or Bug
    has none."""
    parent = single(found, "--parent")
    if kind in PARENTED and parent is None:
        raise Refusal("--parent is required for a %s (hierarchy rule: a Task, Requirement or Question has a parent)"
                      % kind)
    if kind not in PARENTED and parent is not None:
        raise Refusal("--parent is refused for a %s (hierarchy rule: a Feature or Bug has no parent)" % kind)
    return None if parent is None else plain_number("--parent", parent)


def check_blockers(found, parent):
    """The blockers' numbers, in order; one repeated, or the parent, is a duplicate."""
    blockers = []
    for value in found["--blocked-by"]:
        number = plain_number("--blocked-by", value)
        if number == parent:
            raise Refusal("--blocked-by %d is a duplicate (of --parent)" % number)
        if number in blockers:
            raise Refusal("--blocked-by %d is a duplicate" % number)
        blockers.append(number)
    return blockers


def check_tasks(kind, found):
    """The Tasks a Requirement or Bug will hold (--tasks: a plain positive integer, given at most once, default 1), or
    None for a kind the capacity rule doesn't place, which refuses the option. It is the caller's count: later Tasks
    inherit the Requirement's iteration whether or not they fit, so the cap is planning margin, not a guarantee."""
    value = single(found, "--tasks")
    if kind not in CAPPED:
        if value is not None:
            raise Refusal("--tasks is refused for a %s (only a Requirement or Bug holds Tasks the cap counts)" % kind)
        return None
    if value is None:
        return 1
    if not TASKS.fullmatch(value):
        raise Refusal("--tasks %s is not a positive whole number (digits only, at least 1)" % value)
    return int(value)


def read_json(path):
    """The JSON file at path; one that can't be read or isn't JSON is a Refusal naming the file and the cap's key."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as error:
        raise Refusal("%s can't be read: %s: %s" % (CAP_KEY, path, error))


def lookup(value, *keys):
    """value[key]... through the keys, or None where a step isn't a dictionary or lacks the key."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def integer(value):
    """The int a JSON Schema draft-07 integer value is (any number with no fractional part, a boolean never), or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, float) and value.is_integer() else None


def cap_of(key, project_path, schema_path, environ=None, home=None):
    """The per-iteration limit `tracker.<key>` (iterationTaskCap or iterationRequirementCap), checked against the rules
    the schema file declares for it (its type, which must be integer; its minimum, at least 1). It is the project
    file's own value when that names the key, else the owner's broker configuration for this project (handed down in
    PROCESS_ITERATION_LIMITS by a serving broker, else read from ~/.process/brokers/<id>.json), else the kit's default
    (config.json, which effective_project merges in). A violation or an unreadable file is a Refusal naming the key and the rule. No
    JSON Schema validator is a dependency, so the rules that section declares are applied here."""
    where = "tracker." + key
    raw = read_json(project_path)
    project, schema = effective_project(raw), read_json(schema_path)
    rules = lookup(schema, "properties", "tracker", "properties", key)
    if not isinstance(rules, dict):
        raise Refusal("%s has no rules in %s: the schema must define it" % (where, schema_path))
    own = lookup(raw, "tracker")
    if isinstance(own, dict) and key in own:
        source, value = project_path, own[key]
    else:
        slug = lookup(project, "repository", "slug") or set_status.REPOSITORY
        try:
            machine = limits.machine_limits(slug, environ, home) if slug else limits.from_environment(environ)
        except limits.LimitError as error:
            raise Refusal(error.reason)
        tracker = lookup(project, "tracker")
        if key in machine:
            source, value = "the broker configuration of this machine", machine[key]
        elif isinstance(tracker, dict) and key in tracker:
            source, value = project_path, tracker[key]
        else:
            source, value = "the kit's config.json", limits.kit_defaults(KIT)[key]
    cap = integer(value) if rules.get("type") == "integer" else None
    if cap is None:
        raise Refusal("%s is %r in %s, not an integer (the schema's type rule)" % (where, value, source))
    if cap < rules.get("minimum", 1):
        raise Refusal("%s is %d in %s, below the schema's minimum rule of %s" % (where, cap, source, rules.get("minimum", 1)))
    return cap


def task_cap(project_path, schema_path, environ=None, home=None):
    """The per-iteration cap of open Tasks (tracker.iterationTaskCap; see cap_of)."""
    return cap_of(limits.TASKS, project_path, schema_path, environ, home)


def iteration_caps(project_path, schema_path, environ=None, home=None):
    """The Caps of an iteration: open Requirements and Bugs, open Tasks (see cap_of)."""
    return Caps(cap_of(limits.REQUIREMENTS, project_path, schema_path, environ, home),
                task_cap(project_path, schema_path, environ, home))


def check_cap(kind, found):
    """(the Tasks, the cap) of a command line: the cap is read from project.json only for a kind the capacity rule
    places (None for the others), and more Tasks than the cap is a Refusal naming both numbers."""
    tasks = check_tasks(kind, found)
    if kind in CAPPED and tasks > TASK_LIMIT:
        raise Refusal("split the %s before filing: %d proposed Tasks exceed the limit of %d" % (kind, tasks, TASK_LIMIT))
    if kind not in CAPPED:
        return tasks, None
    cap = iteration_caps(set_status.PROJECT_FILE, KIT / "policy/project.schema.json")
    if tasks > cap.tasks:
        raise Refusal("--tasks %d is more than the cap of %d Tasks an iteration holds (%s)" % (tasks, cap.tasks, CAP_KEY))
    return tasks, cap


def build_spec(args, found, body):
    """The Spec of a command line whose options parsed (with the body file's text), or the first Refusal: kind, the kind
    and Status rule, milestone, label, parent, tasks and the cap, blockers."""
    kind = check_kind(found)
    check_status(kind, args[2])
    milestone = check_milestone(found)
    labels = check_labels(kind, found)
    parent = check_parent(kind, found)
    tasks, cap = check_cap(kind, found)
    return Spec(args[0], args[1], args[2], kind, milestone, labels, parent, check_blockers(found, parent), body, tasks, cap)


def parse_options(rest):
    """{option: [values]} of the options after the three positionals; a value missing or an unknown option is
    Malformed."""
    found = {option: [] for option in OPTIONS}
    for i in range(0, len(rest), 2):
        if rest[i] not in found or i + 1 >= len(rest):
            raise Malformed()
        found[rest[i]].append(rest[i + 1])
    return found


MILESTONES = "milestones(first: 100, %sstates: OPEN, query: $milestone) { nodes { title } pageInfo { hasNextPage endCursor } }"
MILESTONE_PAGE_QUERY = """query($owner: String!, $name: String!, $milestone: String!, $after: String!) {
  repository(owner: $owner, name: $name) { m: %s }
}""" % (MILESTONES % "after: $after, ")
ISSUE_OR_PULL = "issueOrPullRequest(number: $%s) { __typename ... on Issue { state } }"


def validate_query(spec):
    """(the batched query, its variables, the aliases that may be NOT_FOUND) for the spec: `l0..` each label by name, `m`
    the open milestones' first page, `p` the parent and `b0..` each blocker. Every value is a variable, never part of
    the text."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    declared = ["$owner: String!", "$name: String!", "$milestone: String!"]
    variables = {"owner": owner, "name": name, "milestone": spec.milestone}
    fields, missing = [], []
    for index, label in enumerate(spec.labels):
        declared.append("$l%d: String!" % index)
        fields.append("l%d: label(name: $l%d) { name }" % (index, index))
        variables["l%d" % index] = label
    fields.append("m: " + MILESTONES % "")
    issues = ([] if spec.parent is None else [("p", spec.parent)]) + [("b%d" % i, n) for i, n in enumerate(spec.blockers)]
    for alias, number in issues:
        declared.append("$%s: Int!" % alias)
        fields.append("%s: %s" % (alias, ISSUE_OR_PULL % alias))
        variables[alias] = number
        missing.append(alias)
    query = "query(%s) {\n  repository(owner: $owner, name: $name) {\n    %s\n  }\n}" % (
        ", ".join(declared), "\n    ".join(fields))
    return query, variables, tuple(missing)


def milestone_is_open(spec, page):
    """Whether an open milestone is titled exactly the spec's: the first page, then each next page, read with a
    milestone-only query, until a match or the last page; a next page with no cursor is a Failure."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    while True:
        if any(node["title"] == spec.milestone for node in page["nodes"]):
            return True
        if not page["pageInfo"]["hasNextPage"]:
            return False
        after = page["pageInfo"]["endCursor"]
        if not after:
            raise set_status.Failure("the milestones have another page but no cursor to read it with")
        page = set_status.graphql(MILESTONE_PAGE_QUERY, {"owner": owner, "name": name, "milestone": spec.milestone,
                                                         "after": after})["repository"]["m"]


def check_issue(option, number, node):
    """Refuse a parent or blocker that doesn't exist (a null node), is a pull request or is closed, naming it."""
    if node is None:
        raise Refusal("%s %d does not exist in %s" % (option, number, set_status.REPOSITORY))
    if node["__typename"] == "PullRequest":
        raise Refusal("%s %d is a pull request, not an issue" % (option, number))
    if node["state"] != "OPEN":
        raise Refusal("%s %d is closed" % (option, number))


def validate_remote(spec):
    """The read that refuses before anything is created, one batched GraphQL query: every label exists (by exact name),
    the milestone is open, the parent and each blocker are open issues of the repository; the first wrong input in that
    order is named."""
    query, variables, missing = validate_query(spec)
    found = set_status.graphql(query, variables, missing)["repository"]
    for index, label in enumerate(spec.labels):
        node = found["l%d" % index]
        if node is None or node["name"] != label:
            raise Refusal("label %s does not exist in %s" % (label, set_status.REPOSITORY))
    if not milestone_is_open(spec, found["m"]):
        raise Refusal("--milestone %s is not an open milestone of %s" % (spec.milestone, set_status.REPOSITORY))
    if spec.parent is not None:
        check_issue("--parent", spec.parent, found["p"])
    for index, blocker in enumerate(spec.blockers):
        check_issue("--blocked-by", blocker, found["b%d" % index])


def with_room(what, start, ordered, tasks, cap, counts):
    """(the title of the first iteration from index `start` of `ordered` that has room for one more Requirement or Bug
    and for `tasks` more Tasks: its open Requirements plus one within `cap.requirements` and its open Tasks plus
    `tasks` within `cap.tasks`, the rule `<what> (<each iteration considered as <title> Requirements <open>/<cap>,
    Tasks <open>/<cap>, with " full" when it lacks room>; <n> Task[s]): <title>`); none with room is (None, the rule
    saying so): the backlog. A `start` past the last iteration is the backlog with no count read; otherwise counts() is
    read once and gives {title: Held}."""
    if start >= len(ordered):
        return None, "%s: no iteration is left to consider: backlog" % what
    held, considered = counts(), []
    words = "%d Task%s" % (tasks, "" if tasks == 1 else "s")
    for each in ordered[start:]:
        title, have = each["title"], held.get(each["title"], Held(0, 0))
        room = have.requirements + 1 <= cap.requirements and have.tasks + tasks <= cap.tasks
        considered.append("%s Requirements %d/%d, Tasks %d/%d%s" % (
            title, have.requirements, cap.requirements, have.tasks, cap.tasks, "" if room else " full"))
        if room:
            return title, "%s (%s; %s): %s" % (what, ", ".join(considered), words, title)
    return None, "%s (%s; %s): %s" % (what, ", ".join(considered), words, NO_ROOM)


def at_offset(what, offset, ordered, day, tasks, cap, counts):
    """(the title of the first iteration with room from the one `offset` after the current one, the rule `what: current
    (<title>) + <offset> (<counts>; <n> Tasks): <title>`, see with_room); a day in no iteration is a Refusal
    (current_iteration). An offset past the last defined iteration is (None, the rule saying so): the backlog, and no
    count is read."""
    current = current_iteration(ordered, day)
    if current + offset >= len(ordered):
        return None, "current (%s) + %d is past the last defined iteration (%s): backlog" % (
            ordered[current]["title"], offset, ordered[-1]["title"])
    return with_room("%s: current (%s) + %d" % (what, ordered[current]["title"], offset), current + offset, ordered,
                     tasks, cap, counts)


def position(ordered, title, whose="the parent's"):
    """The index in `ordered` of the iteration called title; no such iteration is a Failure."""
    found = next((index for index, each in enumerate(ordered) if each["title"] == title), None)
    if found is None:
        raise set_status.Failure("the Iteration field has no iteration %r (%s)" % (title, whose))
    return found


def follow_feature(feature, ordered, day, tasks, cap, counts):
    """(iteration, rule) for a Requirement of a Feature (a Parent): the first iteration with room (see with_room) at or
    after the Feature's when that is after the current one, else from current + 1 (nothing but a Task of a Requirement is added to the
    current iteration); a Feature with no iteration has no target and the Requirement goes to the backlog (only the
    product owner schedules a Feature), with no count read."""
    what = "Requirement of Feature #%d: the Feature's iteration %s" % (feature.number, feature.iteration)
    if feature.iteration is None:
        return None, "Requirement of Feature #%d, which has no iteration: backlog" % feature.number
    start = position(ordered, feature.iteration)
    if start <= current_iteration(ordered, day):
        return at_offset(what + " is not after the current one", 1, ordered, day, tasks, cap, counts)
    return with_room(what, start, ordered, tasks, cap, counts)


def done_status():
    """The Status that finishes an issue on the board: tracker.doneStatus of the project (default Done)."""
    tracker = lookup(effective_project(read_json(set_status.PROJECT_FILE)), "tracker")
    name = tracker.get("doneStatus") if isinstance(tracker, dict) else None
    return name if isinstance(name, str) and name else "Done"


def is_open(node, done):
    """Whether a project item is open work: an issue that is not closed and whose Status is not the done status (read
    without regard to case)."""
    content = node["content"] or {}
    status = (node["status"] or {}).get("name")
    return content.get("state") != "CLOSED" and not (isinstance(status, str) and status.casefold() == done.casefold())


def open_counts():
    """{iteration title: Held(open Requirements and Bugs, open Tasks)} from one paged read of project 2's items (100 a
    page, every page; never gh project item-list). An item counts when it is an open issue (is_open) of type
    Requirement or Bug (a Bug is a Requirement for the cap) or Task and has an Iteration; closed and done work, a Feature,
    a Question, a draft, a pull request, an issue of any other type or none and an item with no Iteration do not. A
    failed read is a Failure."""
    requirements, tasks, after, done = collections.Counter(), collections.Counter(), None, done_status()
    while True:
        args = ["api", "graphql", "-f", "query=" + TASK_COUNT_QUERY, "-f", "owner=" + set_status.OWNER,
                "-F", "number=" + set_status.PROJECT, "-f", "iterationField=" + set_status.ITERATION_FIELD,
                "-f", "statusField=" + set_status.STATUS_FIELD] + ([] if after is None else ["-f", "after=" + after])
        page = set_status.gh(*args)["data"][set_status.OWNER_FIELD]["projectV2"]["items"]
        for node in page["nodes"]:
            kind = ((node["content"] or {}).get("issueType") or {}).get("name")
            if kind in ("Requirement", "Bug", "Task") and node["iteration"] is not None and is_open(node, done):
                (tasks if kind == "Task" else requirements)[node["iteration"]["title"]] += 1
        if not page["pageInfo"]["hasNextPage"]:
            return {title: Held(requirements[title], tasks[title]) for title in {*requirements, *tasks}}
        after = page["pageInfo"]["endCursor"]
        if not after:
            raise set_status.Failure("the project's items have another page but no cursor to read it with")


def furthest_iteration(requirements, ordered):
    """The latest, by position in `ordered`, of the Requirements' iteration titles (None among them is ignored); None
    when no Requirement has one. Titles decide nothing: a title the project doesn't have is a Failure (position)."""
    return limits.furthest(requirements, lambda title: position(ordered, title))


def iteration_for(kind, labels, parent, ordered, day, counts, cap, tasks):
    """(the iteration title the new issue gets or None for the backlog, the rule that gave it): a pure function of the
    kind, the issue's own labels, its Parent (or None), the project's iterations ordered by start date, with `day`
    today, `counts`, the function that reads {iteration title: Held} (called once, only when an iteration is
    considered), the Caps and the Tasks the Requirement or Bug holds (None for the other kinds). It reads nothing else:
    the parent and the iterations are read first. The rules, first match wins: a Task or Question takes its parent's
    iteration and is never refused for capacity, but a parent's iteration that is the current one (is_current) is a
    Refusal naming the rule for a Task whose parent is not a Requirement (a Question follows its parent); a Bug and each
    Requirement go to the first iteration with room from their target (with_room); a Feature goes to the backlog."""
    if kind in ("Task", "Question"):
        if parent.iteration is None:
            return None, "%s of #%d, which has no iteration: backlog" % (kind, parent.number)
        if kind == "Task" and parent.kind != "Requirement" and is_current(parent.iteration, ordered, day):
            raise Refusal(CURRENT_ONLY % (kind, parent.number, parent.iteration))
        return parent.iteration, "%s of #%d: the parent's iteration %s; never refused for capacity" % (
            kind, parent.number, parent.iteration)
    if kind == "Bug":
        return at_offset("Bug", 2, ordered, day, tasks, cap, counts)
    if kind == "Requirement" and "stream:security" in labels:
        return at_offset("Requirement labeled stream:security", 1, ordered, day, tasks, cap, counts)
    if kind == "Requirement" and "debt" in labels:
        return at_offset("Requirement labeled debt", 3, ordered, day, tasks, cap, counts)
    if kind == "Requirement" and parent.kind == "Feature":
        return follow_feature(parent, ordered, day, tasks, cap, counts)
    if kind == "Requirement":
        return at_offset("general application Requirement", 2, ordered, day, tasks, cap, counts)
    return None, "Feature: backlog; only the product owner assigns a Feature an iteration"


def option_value(value, key):
    return None if value is None else value[key]


def project_item_of(nodes):
    """The issue's item on project 2 of the organization among its project items, or None."""
    return next((node for node in nodes if str(node["project"]["number"]) == set_status.PROJECT
                 and node["project"]["owner"] == {"login": set_status.OWNER}), None)


def feature_children(feature):
    """Children(the Feature's own Iteration title on project 2 or None, the Child of each of its Requirements, the Child
    of each of its Questions, the Feature's own item ID on project 2 or None) from one paged GraphQL read (100 sub-issues
    a page, every page; the Feature's own item comes with the first page). A sub-issue is identified by its repository and number (it may belong to another
    repository). A Question is what set_status.is_question says (the configured type or the configured label); a
    Requirement is a sub-issue of type Requirement that is not one; any other sub-issue is left out. A failed read is a
    Failure."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    own, own_item, found, after = None, None, {"Requirement": [], "Question": []}, None
    while True:
        args = ["api", "graphql", "-f", "query=" + SUB_ISSUES_QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
                "-F", "number=%d" % feature] + ([] if after is None else ["-f", "after=" + after])
        issue = set_status.gh(*args)["data"]["repository"]["issue"]
        if after is None:
            item = project_item_of(issue["projectItems"]["nodes"])
            own, own_item = (None, None) if item is None else (option_value(item["iteration"], "title"), item["id"])
        for node in issue["subIssues"]["nodes"]:
            record = {"number": node["number"], "type": node["issueType"], "labels": node["labels"]["nodes"]}
            kind = "Question" if set_status.is_question(record) else (node["issueType"] or {}).get("name")
            if kind in found:
                item = project_item_of(node["projectItems"]["nodes"])
                found[kind].append(Child(node["repository"]["nameWithOwner"], node["number"],
                                         None if item is None else option_value(item["iteration"], "title"),
                                         None if item is None else item["id"]))
        page = issue["subIssues"]["pageInfo"]
        if not page["hasNextPage"]:
            return Children(own, found["Requirement"], found["Question"], own_item)
        after = page["endCursor"]
        if not after:
            raise set_status.Failure("the Feature's sub-issues have another page but no cursor to read it with")


def read_back(number, repository=None, *, require_local_parent=False):
    """Every field of issue #number (of `repository`, default this one) as GitHub shows it, from one GraphQL query:
    {Type, Labels (sorted), Parent, Blocked-by (sorted), Project (the project's number, or None when the issue isn't on
    it), Iteration, Milestone, Status}, None for a field with no value. It takes no expected values and prints nothing."""
    owner, _, name = (repository or set_status.REPOSITORY).partition("/")
    value = set_status.gh("api", "graphql", "-f", "query=" + ISSUE_QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
                          "-F", "number=%d" % number, "-f", "statusField=" + set_status.STATUS_FIELD,
                          "-f", "iterationField=" + set_status.ITERATION_FIELD)
    issue = value["data"]["repository"]["issue"]
    parent = (issue or {}).get("parent")
    if require_local_parent and parent:
        slug = (parent.get("repository") or {}).get("nameWithOwner")
        if not isinstance(slug, str) or slug.casefold() != (owner + "/" + name).casefold():
            raise Refusal("#%d's direct parent cannot be verified in %s/%s" % (number, owner, name))
    return fields_of(issue)


def fields_of(issue):
    """read_back's dictionary from an issue's ISSUE_SELECTION answer (baseline-bugs.py reads the same selection under
    aliases)."""
    item = project_item_of(issue["projectItems"]["nodes"])
    return {"Type": option_value(issue["issueType"], "name"),
            "Labels": sorted(label["name"] for label in issue["labels"]["nodes"]),
            "Parent": option_value(issue["parent"], "number"),
            "Blocked-by": sorted(node["number"] for node in issue["blockedBy"]["nodes"]),
            "Project": None if item is None else set_status.PROJECT,
            "Iteration": None if item is None else option_value(item["iteration"], "title"),
            "Milestone": option_value(issue["milestone"], "title"),
            "Body": body_text(issue["body"]),
            "Status": None if item is None else option_value(item["status"], "name")}


def body_text(text):
    """A body as compared: line ends as \\n and no whitespace at either end (GitHub keeps neither); None stays None."""
    return None if text is None else text.replace("\r\n", "\n").strip()


def show(field, value):
    """A read-back value as printed: none for a field with no value (an Iteration of none is the backlog, a Body is
    its length in characters, never its text)."""
    if field == "Iteration":
        return value or "none (backlog)"
    if value is None or value == []:
        return "none"
    if field == "Body":
        return "%d characters" % len(value)
    if field == "Parent":
        return "#%d" % value
    if field == "Blocked-by":
        return ", ".join("#%d" % number for number in value)
    return ", ".join(value) if field == "Labels" else str(value)


def report(number, actual, fields=FIELDS[:-1], expected=None):
    """Print the fields (by default every one but Status, which set_status printed) as `#<n> <Field>: <value>`; a Body
    equal to the expected one prints as `matches the body file`."""
    for field in fields:
        same = field == "Body" and expected is not None and actual[field] == expected[field]
        print("#%d %s: %s" % (number, field, "matches the body file" if same else show(field, actual[field])))


def expected_fields(spec, iteration):
    """The values read_back should return for a new issue made from the spec with the computed iteration."""
    return {"Type": spec.kind, "Labels": sorted(spec.labels), "Parent": spec.parent,
            "Blocked-by": sorted(spec.blockers), "Project": set_status.PROJECT, "Iteration": iteration,
            "Milestone": spec.milestone, "Body": body_text(spec.body), "Status": spec.status}


def compare(expected, actual):
    """[(field, expected, actual)] for each field, in FIELDS order, whose read-back value is empty or differs from the
    expected one; labels and blockers are compared as sets, and an expected None matches only None."""
    ordered = ("Labels", "Blocked-by")
    return [(field, expected[field], actual[field]) for field in FIELDS
            if (sorted(expected[field]) != sorted(actual[field]) if field in ordered
                else expected[field] != actual[field])]


CRITERIA_HEADING = re.compile(r"^###\s+Acceptance criteria\s*$")  # as .process/scripts/criteria.py
CRITERION_LINE = re.compile(r"^\s*(?:-\s*\[[ xX]\]\s*)?(\d+)\.\s+(.*)$")
THEN = re.compile(r"\bthen\b", re.IGNORECASE)
TRAIN = re.compile(r"\btrain\b", re.IGNORECASE)
MERGE = re.compile(r"\bmerg(?:e|es|ed|ing)\b", re.IGNORECASE)
TRAIN_MERGE = ("body criterion %s requires the commit merged to the train; a criterion is met at Complete and the "
               "merge commit is cited at Done (definition-of-complete.md rule 7)")


def requires_train_merge(text):
    """Whether one criterion's outcome, the text after its first "then" (all of it when it has none), refers to the
    train merge."""
    then = THEN.search(text)
    outcome = text if then is None else text[then.end():]
    return TRAIN.search(outcome) is not None and MERGE.search(outcome) is not None


def task_criteria(text):
    """(number, text) of each numbered criterion under the Acceptance criteria heading, up to the next heading, with
    its wrapped continuation lines (up to a blank line or the next criterion) joined by spaces."""
    inside, current = False, None
    for line in text.splitlines() + [""]:
        found = CRITERION_LINE.match(line) if inside else None
        if current is not None and (found or not line.strip() or line.startswith("#")):
            yield current[0], " ".join(current[1])
            current = None
        if line.startswith("#"):
            inside = CRITERIA_HEADING.match(line) is not None
        elif found:
            current = (found.group(1), [found.group(2)])
        elif current is not None:
            current[1].append(line.strip())


def train_merge_refusal(kind, text):
    """The refusal message for the first criterion of a Task body that refers to the train merge, else None (definition-of-complete.md rule 7). A criterion refers to it when its outcome, the text after its first "then" (all
    of it when it has none, wrapped lines joined), has the word "train" and a form of "merge", in any case; there is no
    exemption for negation, Done or wording, and its Given and when parts are never checked. Criteria are the numbered
    lines under the `### Acceptance criteria` heading."""
    if kind != "Task":
        return None
    for number, criterion in task_criteria(text):
        if requires_train_merge(criterion):
            return TRAIN_MERGE % number
    return None


def read_issue(number, *, as_blocker=False):
    """The Parent record (number, Type, project Iteration, Parent number, Blocked-by) of an issue from one read_back; a
    failed read is a Failure."""
    found = read_back(number)
    kind = found["Type"]
    if (as_blocker or kind is None) and set_status.QUESTION_LABEL in found["Labels"]:
        kind = "Question"
    targets = ()
    if kind == "Question":
        content = dict(sections(found["Body"] or "")).get("What it blocks", "")
        # The Question template names its targets as a list of issue references, or "nothing".
        # A reference in a sentence (for example "does not block #5") is not a declaration.
        refs = content.replace(",", " ").split()
        refs = [ref for ref in refs if ref not in ("-", "*")]
        if all(re.fullmatch(r"#[1-9][0-9]*", ref) for ref in refs):
            targets = tuple(int(ref[1:]) for ref in refs)
    return Parent(number, kind, found["Iteration"], found["Parent"], tuple(found["Blocked-by"]), targets)


def read_parent(number):
    """The Parent record of the new issue's parent; None with no parent."""
    return None if number is None else read_issue(number)


def read_blockers(numbers, parent):
    """Read each proposed blocker and its distinct parents before a dependency is written."""
    blockers = [read_issue(number, as_blocker=True) for number in numbers]
    parents = {} if parent is None else {parent.number: parent}
    for blocker in blockers:
        if blocker.parent is not None and blocker.parent not in parents:
            parents[blocker.parent] = read_issue(blocker.parent)
    return blockers, parents


def named(kind):
    return kind or "no-type issue"


def refusal_for(kind, own, blocker, parents, target=None):
    """The refusal line (exit 2, naming the blocker, its kind and parent, and the blocker to remove) for a blocker of a
    new Task or Requirement, or None when the kind's rule allows it: a Task is blocked only by a Task under the same
    Requirement, a Requirement only by a Requirement under the same Feature, or under another Feature (the Feature
    link rule)."""
    if target is not None and blocker.kind == "Question" and target in blocker.question_targets:
        return None
    if kind not in BOUNDARY or own is None:
        if kind in ("Feature", "Bug") and kind == blocker.kind and own is None and blocker.parent is None:
            return None
        return "--blocked-by %d (%s) is outside the %s dependency boundary: remove --blocked-by %d" % (
            blocker.number, named(blocker.kind), named(kind), blocker.number)
    needed, parent = BOUNDARY[kind], parents.get(blocker.parent)
    head = "--blocked-by %d is a %s under %s" % (blocker.number, named(blocker.kind), "no parent" if parent is None
                                                  else "#%d (%s)" % (parent.number, named(parent.kind)))
    if own.kind != needed:
        return "%s; the %s's parent #%d is a %s, not a %s, so it takes no blocker: remove --blocked-by %d" % (
            head, kind, own.number, named(own.kind), needed, blocker.number)
    other_feature = kind == "Requirement" and parent is not None and parent.kind == needed
    if blocker.kind == kind and (blocker.parent == own.number or other_feature):
        return None
    return "%s; a %s is blocked only by a %s under the same %s (#%d): remove --blocked-by %d" % (
        head, kind, kind, needed, own.number, blocker.number)


def boundary(kind, own, blockers, parents, target=None):
    """(the blockers kept for the create, the Feature links [(A, B, already)] to make, the first refusal or None) for the
    blockers (records) of a new issue of `kind` whose parent is `own`, in blocker order. A Requirement with a blocker
    under another Feature keeps none, and its Feature `own` is linked to each other Feature once."""
    for blocker in blockers:
        refusal = refusal_for(kind, own, blocker, parents, target)
        if refusal:
            return [], [], refusal
    others = list(dict.fromkeys(blocker.parent for blocker in blockers
                               if kind == "Requirement" and blocker.kind == kind and blocker.parent != own.number))
    if kind == "Requirement" and others:
        return [], [(own.number, other, other in own.blockers) for other in others], None
    return [blocker.number for blocker in blockers], [], None


def removal_lines(own, blockers, links):
    """What is printed before the create when the blockers are left off for the Feature links: a line for each given
    blocker and the line that the Requirement is created with none; nothing without links."""
    if not links:
        return []
    return [("Blocker #%d is a Requirement of Feature #%d: --blocked-by %d is removed, because a Requirement that "
             "depends on another Feature has no blockers" % (blocker.number, own.number, blocker.number))
            if blocker.parent == own.number else
            ("Blocker #%d is a Requirement of Feature #%d, not of Feature #%d: --blocked-by %d is removed; Feature #%d "
             "is to be blocked by Feature #%d" % (blocker.number, blocker.parent, own.number, blocker.number,
                                                   own.number, blocker.parent))
            for blocker in blockers] + [NO_BLOCKERS]


def later(ordered, dependent, blocker):
    """Whether a blocker's iteration comes after the dependent's: the backlog (None) is after every iteration, and a
    dependent in the backlog never depends on a later one."""
    if dependent is None:
        return False
    return blocker is None or (position(ordered, blocker, "a blocker's") > position(ordered, dependent, "a dependent's"))


def move_line(dependent, blocker):
    """The needed move of (number, kind, iteration) blocked by (number, kind, iteration), for the product owner."""
    number, kind, iteration = dependent
    other, other_kind, other_iteration = blocker
    fix = ("#%d to %s or earlier, or #%d to the backlog" % (other, iteration, number) if other_iteration is None else
           "#%d to %s or later, or #%d to %s or earlier" % (number, other_iteration, other, iteration))
    return MOVE % (number, kind, iteration, other, other_kind, other_iteration or "backlog", fix)


def iteration_moves(number, kind, iteration, kept, own, links, parents, ordered):
    """The needed-move lines of a new Requirement #number (its computed iteration) blocked by the kept blockers
    (records), and of its Feature `own` blocked by each linked Feature (made or already there), whose blocker is in a
    later iteration or the backlog. Only a Requirement has any: a new Feature is in the backlog. Nothing is moved."""
    if kind != "Requirement":
        return []
    pairs = [((number, kind, iteration), (each.number, each.kind, each.iteration)) for each in kept]
    pairs += [((feature, "Feature", own.iteration), (other, "Feature", parents[other].iteration))
              for feature, other, _ in links]
    return [move_line(dependent, blocker) for dependent, blocker in pairs if later(ordered, dependent[2], blocker[2])]


def today():
    """The machine's local calendar date: the project's iteration dates are calendar dates, and nothing the caller
    supplies (no argument, no environment variable) can change it."""
    return datetime.date.today()


ITERATION_FIELDS = []  # the Iteration field read in this run, so a run reads it once (several issues share it)


def iteration_field():
    """The project's Iteration field (its ID and configuration), in one read per run."""
    if not ITERATION_FIELDS:
        value = set_status.gh("api", "graphql", "-f", "query=" + ITERATION_QUERY, "-f", "owner=" + set_status.OWNER,
                              "-F", "number=" + set_status.PROJECT, "-f",
                              "iterationField=" + set_status.ITERATION_FIELD)
        ITERATION_FIELDS.append(value["data"][set_status.OWNER_FIELD]["projectV2"]["field"])
    return ITERATION_FIELDS[0]


def iterations(field):
    """Every iteration of the field, completed ones included, ordered by start date."""
    configuration = field["configuration"]
    return sorted(configuration["iterations"] + configuration["completedIterations"],
                  key=lambda found: datetime.date.fromisoformat(found["startDate"]))


def current_iteration(ordered, day):
    """The index in `ordered` of the iteration whose dates contain `day` (its start day is inside, its end day, the
    start plus its duration, is not); a day in no iteration is a Refusal naming it."""
    for index, found in enumerate(ordered):
        start = datetime.date.fromisoformat(found["startDate"])
        if start <= day < start + datetime.timedelta(days=found["duration"]):
            return index
    raise Refusal("%s is in no iteration of the project's Iteration field" % day.isoformat())


def is_current(title, ordered, day):
    """Whether the iteration called title is the current one (current_iteration) on `day`; a day in no iteration has no
    current iteration, so no title is current then."""
    try:
        return ordered[current_iteration(ordered, day)]["title"] == title
    except Refusal:
        return False


def iteration_ids(field, title):
    """(the Iteration field's ID, the ID of the iteration called title) from the project's field; no such iteration is a
    Failure."""
    ordered = iterations(field)
    return field["id"], ordered[position(ordered, title)]["id"]


def plan_iteration(spec, parent):
    """The Plan (the iteration the new issue gets or None, the rule that gave it, the IDs to set it with or None, the
    project's iterations in order, and the Feature step or None), read before the create after the parent: the Iteration
    field is read once per run, whatever the kind, and its iterations are used unless the kind needs none (a Feature, or
    a Task or Question whose parent has no iteration). A date in no iteration is refused (a Refusal) by the rule that
    needs the current iteration, before the create, and so is a Task whose parent is in the current iteration
    and is not a Requirement. The Feature step is for a Requirement of a Feature that gets an
    iteration."""
    field = iteration_field()
    needs_field = not (spec.kind == "Feature" or (spec.kind in ("Task", "Question") and parent.iteration is None))
    ordered = iterations(field) if needs_field else []
    iteration, rule = iteration_for(spec.kind, spec.labels, parent, ordered, today(), open_counts, spec.cap, spec.tasks)
    follows = spec.kind == "Requirement" and parent.kind == "Feature" and iteration is not None
    return Plan(iteration, rule, None if iteration is None else iteration_ids(field, iteration), ordered,
                Follow(parent.number, parent.iteration, ordered, field) if follows else None)


def set_item_iteration(project_id, item, target):
    """Set the Iteration of the project item `item` through a GraphQL mutation (never gh project item-edit)."""
    field_id, iteration_id = target
    set_status.gh("api", "graphql", "-f", "query=" + SET_ITERATION, "-f", "project=" + project_id,
                  "-f", "item=" + item, "-f", "field=" + field_id, "-f", "iteration=" + iteration_id)


def set_iteration(project_id, number, target):
    """Set the Iteration of issue #number of this repository (added to the project first if it isn't on it: the new
    issue, and the Feature a Requirement is filed under)."""
    set_item_iteration(project_id, set_status.project_item_id(number), target)


class PartialCreate(set_status.Failure):
    """gh issue create printed the new issue's URL but exited nonzero (an issue exists whose fields may be missing);
    `limited` when that exit was a rate limit (set_status.rate_limited)."""

    def __init__(self, reason, number, url, limited=False):
        super().__init__(reason)
        self.number, self.url, self.limited = number, url, limited


def create_issue(spec):
    """(number, URL) of a new issue in the registered repository, from the URL `gh issue create` prints, made with the
    spec's type, milestone, labels, parent and blockers (gh sets the type, parent and blockers after it makes the issue,
    and prints the URL last). Nonzero exit or output that isn't exactly one issue URL in the repository is a Failure
    that says an issue with the title may exist; a nonzero exit after a URL is a PartialCreate."""
    args = ["issue", "create", "--repo", set_status.REPOSITORY, "--title", spec.title, "--body-file", spec.body_file,
            "--type", spec.kind, "--milestone", spec.milestone]
    for label in spec.labels:
        args += ["--label", label]
    if spec.parent is not None:
        args += ["--parent", str(spec.parent)]
    for blocker in spec.blockers:
        args += ["--blocked-by", str(blocker)]
    # set_status.run keeps stdout when gh exits nonzero: gh prints the URL of an issue whose attachments failed, and
    # that URL is the only way to find the issue. The output is read as UTF-8 with replacement characters, stripped.
    done = set_status.run(args)
    code, out, err = (done.returncode, done.stdout.decode("utf-8", "replace").strip(),
                      done.stderr.decode("utf-8", "replace").strip())
    match = ISSUE_URL.fullmatch(out)
    if code == 0 and match:
        return int(match.group(1)), out
    reason = ("gh issue create failed (exit %d): %s" % (code, err) if code else
              "gh issue create printed %r, not an issue URL in %s" % (out, set_status.REPOSITORY))
    if match:
        raise PartialCreate(reason, int(match.group(1)), out, set_status.rate_limited(done))
    raise (set_status.RateLimited if set_status.rate_limited(done) else set_status.Failure)(
        reason + MAY_EXIST % spec.title)


def create_requirement_task(spec, expected, target):
    root = Path(set_status.PROJECT_FILE).parent.parent
    payload = dict(title=spec.title, body=spec.body, milestone=spec.milestone, labels=spec.labels, blockers=spec.blockers,
                   expectedIteration=target[1] if target else None)
    gap = os.environ.get("PROCESS_ACCEPTANCE_GAP")
    if gap:
        identity, criterion = gap.rsplit(":", 1)
        payload["acceptanceGap"] = dict(identity=identity, criterion=int(criterion))
    try:
        response = subprocess.run(argv_for(KIT/"bin/process", "create-task", "--project", root,
                                   "--requirement", str(spec.parent)), input=json.dumps(payload), capture_output=True,
                                  text=True, timeout=390)
    except OSError as error:
        raise set_status.Failure("Requirement Task creation could not start the installed process command") from error
    if response.returncode:
        raise set_status.Failure(response.stderr.strip() or "Requirement Task creation refused")
    result = json.loads(response.stdout)
    number, token = result["number"], result["token"]
    if (result["parent"] != spec.parent or type(number) != int or number < 1
            or not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{48}",token)):
        raise set_status.Failure("Requirement Task creation lacks its broker receipt")
    url = "https://github.com/%s/issues/%d" % (set_status.REPOSITORY, number)
    expected["Body"] = body_text("<!-- process-task:" + token + " -->\n\n" + spec.body)
    if spec.blockers:
        try:
            existing = set_status.api_listing("repos/%s/issues/%d/dependencies/blocked_by" % (set_status.REPOSITORY, number))
            attached = {item["number"] for item in existing}
            for blocker in spec.blockers:
                if blocker not in attached:
                    edit_issue.link("blocked-by", number, blocker)
        except set_status.Failure as error:
            raise PartialCreate(str(error), number, url, isinstance(error,set_status.RateLimited)) from error
    return number, url


def broker_debt(spec,iteration,finding):
    if not re.fullmatch(r"[a-f0-9]{64}",finding) or spec.status!="Todo" or spec.blockers or "debt" not in spec.labels:
        raise Refusal("incidental findings require an independent Todo debt Requirement")
    return broker_requirement(spec,iteration,finding,"create-debt")


def broker_requirement(spec,iteration,receipt,operation):
    if spec.kind!="Requirement" or spec.status!="Todo" or spec.blockers or not re.fullmatch(r"[a-f0-9]{64}",receipt):
        raise Refusal("Requirement creation requires a signed filing receipt and independent Todo placement")
    proposal=dict(title=spec.title,body=spec.body,feature=spec.parent,milestone=spec.milestone,
                  labels=spec.labels,tasks=spec.tasks,iteration=iteration)
    root=Path(set_status.PROJECT_FILE).parent.parent
    result=subprocess.run(argv_for(KIT/"bin/process",operation,"--project",root),
                          input=json.dumps(dict(finding=receipt,proposal=proposal)),text=True,capture_output=True,timeout=390)
    if result.returncode:
        raise set_status.Failure(result.stderr.strip() or "debt Requirement creation needs readback")
    record=json.loads(result.stdout)
    if type(record.get("number"))!=int or record["number"]<1 or type(record.get("reuse"))!=bool:
        raise set_status.Failure("missing debt Requirement receipt")
    return record


def broker_question(spec,identity):
    if spec.kind!="Question" or spec.status!="Asked" or spec.blockers:
        raise Refusal("worker product questions require Asked with no proposed dependencies")
    root=Path(set_status.PROJECT_FILE).parent.parent
    proposal=dict(title=spec.title,body=spec.body,parent=spec.parent,milestone=spec.milestone,labels=spec.labels)
    result=subprocess.run(argv_for(KIT/"bin/process","create-question","--project",root),
                          input=json.dumps(dict(question=identity,proposal=proposal)),text=True,capture_output=True,timeout=390)
    if result.returncode:
        raise set_status.Failure(result.stderr.strip() or "Question creation needs readback")
    record=json.loads(result.stdout)
    token = record.get("token")
    if (type(record.get("number")) != int or record["number"] < 1
            or not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{48}", token)):
        raise set_status.Failure("missing Question creation receipt")
    return record


def same_kind(error, message):
    """A Failure of `message` that is a RateLimited when `error` is one, so a rate limit still ends the run with exit 75."""
    return (set_status.RateLimited if isinstance(error, set_status.RateLimited) else set_status.Failure)(message)


def guarded(number, url, advice, call):
    """call()'s result; a Failure or gh output of the wrong shape is a Failure that names the created issue and says
    what to do with it (a RateLimited stays one)."""
    cause = None
    try:
        return call()
    except set_status.Failure as error:
        reason, cause = str(error), error
    except UNEXPECTED as error:
        reason = "unexpected gh output: %r" % (error,)
    raise same_kind(cause, "%s; #%d (%s) was created and left open; %s" % (reason, number, url, advice))


def conclude(number, url, differences):
    """Exit 0 for no differences; otherwise a line for each (naming the issue, its URL and the field) and the line that
    names the fields to edit, exit 3."""
    for field, expected, actual in differences:
        print("new-issue: #%d (%s) %s is %s, expected %s" % (number, url, field, show(field, actual),
                                                            show(field, expected)), file=sys.stderr)
    if differences:
        print(DIFFERS % (number, url, ", ".join(difference[0] for difference in differences)), file=sys.stderr)
    return 3 if differences else 0


def check_fields(number, url, expected, project_id, target):
    """After the Status is set: the Iteration when one is expected, then the read-back, printed and compared."""
    if target is not None:
        guarded(number, url, CHECK % "Iteration", lambda: set_iteration(project_id, number, target))
    actual = guarded(number, url, CHECK % "every field", lambda: read_back(number))
    report(number, actual, expected=expected)
    return conclude(number, url, compare(expected, actual))


def partial_create(partial, expected):
    """A create that printed the issue's URL and failed: read the issue back and name every field that isn't as asked.
    A rate limit makes no read: after the Created line it is a RateLimited naming the issue (exit 75)."""
    print(CREATED % (partial.number, partial.url), flush=True)
    if partial.limited:
        raise set_status.RateLimited("%s; #%d (%s) was created and left open; %s" % (
            partial, partial.number, partial.url, CHECK % "every field"))
    actual = guarded(partial.number, partial.url, CHECK % "every field", lambda: read_back(partial.number))
    report(partial.number, actual, FIELDS, expected)
    return conclude(partial.number, partial.url, compare(expected, actual))


class FeatureOffProject(Exception):
    """The Feature has no item on project 2, so its Iteration is never set (set_iteration would add it with no Status);
    `furthest` is the iteration it should hold."""

    def __init__(self, furthest):
        super().__init__(furthest)
        self.furthest = furthest


def fail(reason):
    """Raise a Failure with the reason (for guarded to name the created issue and say what to do)."""
    raise set_status.Failure(reason)


def check_feature_target(issue, furthest, ordered):
    """Raise a Failure before a Feature-step write targeting the current iteration."""
    if is_current(furthest, ordered, today()):
        fail("%s's furthest Requirement's iteration %s is the current iteration; new-issue.sh never writes it "
             "(nothing but a Task of a Requirement under work is placed in the current iteration)"
             % (issue, furthest))


def settle_feature(number, iteration, follow, project_id):
    """(the Feature's Children as the last read showed them, the furthest iteration, whether the first read already
    showed the Feature there) once the Feature's Iteration is its furthest Requirement's. Every attempt reads the Feature
    afresh (its own Iteration and item, and its Requirements), never the iteration read before the create. The new
    Requirement #number counts at the iteration that read shows for it, and as `iteration` (its computed placement) only
    when the read lacks it or shows it with no iteration. A Feature with no item on project 2 is never set: it is a
    FeatureOffProject. A Feature that differs is set with the mutation and the next attempt's read checks it, and one
    that matches ends the step. A write to the current iteration is a Failure. At most FEATURE_ATTEMPTS reads are
    made; a Feature still differing at the last is a Failure naming both iterations."""
    changed = False
    for attempt in range(FEATURE_ATTEMPTS):
        children = feature_children(follow.number)
        new = [each.iteration for each in children.requirements
               if (each.repository, each.number) == (set_status.REPOSITORY, number) and each.iteration is not None]
        furthest = furthest_iteration([each.iteration for each in children.requirements
                                       if (each.repository, each.number) != (set_status.REPOSITORY, number)]
                                      + (new or [iteration]), follow.ordered)
        if children.item is None:
            raise FeatureOffProject(furthest)
        if children.iteration == furthest:
            return children, furthest, not changed
        if attempt + 1 < FEATURE_ATTEMPTS:
            check_feature_target("Feature #%d" % follow.number, furthest, follow.ordered)
            set_iteration(project_id, follow.number, iteration_ids(follow.field, furthest))
            changed = True
    raise set_status.Failure("Feature #%d's Iteration is %s, its furthest Requirement's is %s after %d attempts"
                             % (follow.number, show("Iteration", children.iteration), furthest, FEATURE_ATTEMPTS))


def reference(child):
    """How a sub-issue is named in a line or a message: #n in this repository, owner/name#n in another."""
    return "#%d" % child.number if child.repository == set_status.REPOSITORY else "%s#%d" % (child.repository, child.number)


def follow_question(child, follow, furthest, project_id):
    """Set the Question `child` (on project 2: it has an item) to the Feature's iteration `furthest`, through its own
    project item, and read it back from its own repository; True when it was already there and nothing was set. A
    write to the current iteration or a Question that doesn't read back at the target is a Failure."""
    if child.iteration == furthest:
        return True
    check_feature_target("Question %s" % reference(child), furthest, follow.ordered)
    set_item_iteration(project_id, child.item, iteration_ids(follow.field, furthest))
    actual = read_back(child.number, child.repository)["Iteration"]
    if actual != furthest:
        raise set_status.Failure("Question %s's Iteration reads back as %s, expected %s"
                                 % (reference(child), show("Iteration", actual), furthest))
    return False


def refuse_off_project(children):
    """Raise the Failure that names each Question of `children`, none of which has an item on project 2 (none is added:
    set_iteration would add it with an Iteration and no Status)."""
    raise set_status.Failure("; ".join("Question %s is not on project 2" % reference(child) for child in children))


def furthest_feature(number, url, follow, project_id, iteration):
    """The Feature step, after the Requirement #number (placed in `iteration`) was created, set and read back: the
    Feature's Iteration becomes the furthest of its Requirements' (settle_feature), then each of its Questions on
    project 2 with another iteration is set to it and read back (follow_question). A write to the current iteration
    stops the step with a Failure. A Question not on the project is never
    added; the others are settled first, and then it is a Failure (refuse_off_project). Prints `#<feature> Iteration:
    <title> (rule: ...)` and a line for each Question, and returns exit code 0; a failure is a Failure naming the Feature
    or the Question, the Requirement and what to do."""
    try:
        children, furthest, unchanged = guarded(
            number, url, "Feature #%d follows its furthest Requirement: set its Iteration by hand on the project"
            % follow.number, lambda: settle_feature(number, iteration, follow, project_id))
    except FeatureOffProject as off:
        guarded(number, url, "add Feature #%d to the project, set its Status, set its Iteration to %s, move its Questions "
                "with it, then read each back" % (follow.number, off.furthest),
                lambda: fail("Feature #%d is not on project 2" % follow.number))
    print("#%d Iteration: %s (rule: %s, %s%s)" % (follow.number, furthest, FEATURE_STEP, furthest,
                                                  "; unchanged" if unchanged else ""), flush=True)
    for child in [each for each in children.questions if each.item is not None]:
        already = guarded(number, url, "Question %s follows Feature #%d: set its Iteration by hand on the project"
                          % (reference(child), follow.number),
                          lambda: follow_question(child, follow, furthest, project_id))
        print("%s Iteration: %s (rule: %s, #%d%s)" % (reference(child), furthest, QUESTION_STEP, follow.number,
                                                      "; unchanged" if already else ""), flush=True)
    off = [each for each in children.questions if each.item is None]
    if off:
        guarded(number, url, "add %s to the project, set its Status to %s (.process/workflows/questions.md) and its "
                "Iteration to %s (Feature #%d's), then read both back"
                % (", ".join(reference(child) for child in off), QUESTION_STATUSES, furthest, follow.number),
                lambda: refuse_off_project(off))
    return 0


def make_links(number, url, links, advise):
    """Block each Feature A of the links by Feature B (edit_issue.link, as edit-issue.sh does), printing `#A is blocked
    by #B`, or `#A is already blocked by #B` for a link already there, and then advise(link)'s lines before the next
    link is tried. A failed link is a Failure naming the new issue and, as edit-issue.sh commands, every link not
    made."""
    for index, (feature, other, already) in enumerate(links):
        if already:
            print("#%d is already blocked by #%d" % (feature, other), flush=True)
        else:
            try:
                guarded(number, url, link_advice(feature, other),
                        lambda: edit_issue.link("blocked-by", feature, other))
            except set_status.Failure as error:
                raise same_kind(error, "\n".join([str(error)] + [
                    "new-issue: " + link_advice(each, then) for each, then, kept in links[index + 1:] if not kept]))
        for line in advise(links[index]):
            print(line)


def pending(code, links):
    """`code`; 3 when it is 0 but a link is still to add: no link is made after a create that failed."""
    return code or (3 if any(not already for _, _, already in links) else 0)


def unmade(code, links):
    """`code`; for an exit that made no links, each link to add is named on stderr."""
    for feature, other, already in links if code else []:
        if not already:
            print("new-issue: " + link_advice(feature, other), file=sys.stderr)
    return code


RATE_LIMITED = 75  # the exit code of a run that set_status.RateLimited (gh's exit 75 or its rate-limit text) ended


def reported(call):
    """call()'s exit code as set_status.reported gives it (a Failure, or gh output of the wrong shape, is printed and
    exits 3), except that a RateLimited is printed the same way and exits 75, with no further gh call."""
    def ending():
        try:
            return call()
        except set_status.RateLimited as error:
            print("new-issue: %s" % error, file=sys.stderr)
            return RATE_LIMITED
    return set_status.reported("new-issue", ending, UNEXPECTED)


def naming(links, call):
    """call()'s exit code, for every step after the Created line that comes before the links: a Failure, or gh output of
    the wrong shape, is printed as `reported` does and exits 3 (a rate limit 75), and any nonzero exit then names each
    link still to add (unmade)."""
    return unmade(reported(call), links)


def settle(number, url, spec, expected, project_id, target):
    """Record placement before a status gate that reads it. Verify all fields after publication."""
    if (target is not None and spec.status in {"Planned","In Progress"} and spec.kind in {"Task","Requirement"}
            and set_status.TRACKER.get("requirementCoverage")):
        guarded(number,url,CHECK % "Iteration",lambda:set_iteration(project_id,number,target))
        target=None
    command = shlex.join(["bash", str(KIT / "scripts/set-status.sh"), str(number), spec.status])
    code = guarded(number, url, "finish it with " + command,
                   lambda: set_status.set_status(number, spec.status))
    return code or check_fields(number, url, expected, project_id, target)


def check_task_parent(number,kind):
    if kind not in {"Requirement","Bug"}:
        raise Refusal(f"#{number} is {kind or 'untyped'}; a Task needs a native Requirement or Bug parent")
    if kind=="Bug":
        held=sum(1 for row in set_status.sub_issues(number) if (row.get("type") or {}).get("name")=="Task")
        if held>=TASK_LIMIT:
            raise Refusal(f"Bug #{number} already holds {held} Tasks: an agent files no more than {TASK_LIMIT} under "
                          "one Bug (only the product owner adds more, by hand)")


def new_issue(spec, filed=None,*,question=None):
    """Files the spec's issue and returns the exit code; the number of an issue it created is appended to `filed` (a
    --many run's list, so a later entry's `@k` can name it)."""
    with open(spec.body_file, encoding="utf-8") as f:
        message = train_merge_refusal(spec.kind, f.read())
    if message is not None:
        raise Refusal(message)
    validate_remote(spec)
    ids = set_status.status_ids(spec.status)
    parent = read_parent(spec.parent)
    if spec.kind=="Task":
        check_task_parent(spec.parent,parent.kind)
    blockers, parents = read_blockers(spec.blockers, parent)
    if blockers:
        kept, links, refusal = boundary(spec.kind, parent, blockers, parents)
        if refusal:
            raise Refusal(refusal)
    else:
        kept, links = spec.blockers, []
    iteration, rule, target, ordered, follow = plan_iteration(spec, parent)
    print("Iteration: %s (rule: %s)" % (show("Iteration", iteration), rule), flush=True)
    for line in removal_lines(parent, blockers, links):
        print(line, flush=True)
    spec = spec._replace(blockers=kept)
    expected = expected_fields(spec, iteration)
    try:
        if question:
            record=broker_question(spec,question)
            number=record["number"]
            url="https://github.com/%s/issues/%d" % (set_status.REPOSITORY,number)
            expected["Body"]=body_text("<!-- process-question:"+record["token"]+" -->\n\n"+spec.body)
            actual=read_back(number)
            if actual["Status"] in {"Asked","Answered","Resolved"}:
                expected["Status"]=actual["Status"]
                print(CREATED % (number,url),flush=True)
                return check_fields(number,url,expected,None if target is None else ids[0],target)
            # Any other Status is the board's default for a new item: the Question is finished as Asked below.
        elif spec.kind=="Requirement" and (os.environ.get("PROCESS_DEBT_FINDING") or os.environ.get("PROCESS_PLANNED_REQUIREMENT")):
            planning=os.environ.get("PROCESS_PLANNED_REQUIREMENT")
            record=(broker_requirement(spec,iteration,planning,"create-requirement") if planning else
                    broker_debt(spec,iteration,os.environ["PROCESS_DEBT_FINDING"]))
            number=record["number"]
            url="https://github.com/%s/issues/%d" % (set_status.REPOSITORY,number)
            if record["reuse"]:
                actual=read_back(number)
                if (actual["Parent"]!=spec.parent or actual["Type"]!="Requirement" or (not planning and "debt" not in actual["Labels"])
                        or actual["Project"]!=set_status.PROJECT or not actual["Status"]):
                    raise set_status.Failure("matching debt Requirement changed before reuse")
                if filed is not None:
                    filed.append(number)
                print(("Reused planned Requirement" if planning else "Reused debt Requirement")+" #%d (%s)" % (number,url),flush=True)
                return 0
            if iteration!=record["iteration"]:
                iteration=record["iteration"]
                field=iteration_field()
                if iteration and is_current(iteration,iterations(field),today()):
                    raise Refusal("previously reserved debt placement now falls in the current iteration")
                target=iteration_ids(field,iteration) if iteration else None
                follow=Follow(parent.number,parent.iteration,iterations(field),field) if iteration else None
            expected["Iteration"]=iteration
            prefix="<!-- process-planning:" if planning else "<!-- process-debt:"
            expected["Body"]=body_text(prefix+record["token"]+" -->\n\n"+spec.body)
            if planning:
                actual=read_back(number)
                if actual["Status"] and actual["Status"]!=spec.status:
                    print(CREATED % (number,url),flush=True)
                    expected["Status"]=actual["Status"]
                    return conclude(number,url,compare(expected,actual))
        elif spec.kind == "Task" and parent.kind == "Requirement":
            number, url = create_requirement_task(spec, expected, target)
            if os.environ.get("PROCESS_RESUME_PLANNED_TASK")=="1":
                actual=read_back(number)
                if actual["Status"] and actual["Status"]!=spec.status:
                    print(CREATED % (number,url),flush=True)
                    expected["Status"]=actual["Status"]
                    return conclude(number,url,compare(expected,actual))
        else:
            number, url = create_issue(spec)
    except PartialCreate as partial:
        if filed is not None:
            filed.append(partial.number)
        return naming(links, lambda: pending(partial_create(partial, expected), links))
    if filed is not None:
        filed.append(number)
    print(CREATED % (number, url), flush=True)
    code = naming(links, lambda: settle(number, url, spec, expected, None if target is None else ids[0], target))
    if code:
        return code
    if follow is not None:
        code = naming(links, lambda: furthest_feature(number, url, follow, ids[0], iteration))
        if code:
            return code
    kept_records = [blocker for blocker in blockers if blocker.number in kept]
    make_links(number, url, links, lambda link: iteration_moves(number, spec.kind, iteration, [], parent, [link],
                                                                parents, ordered))
    for line in iteration_moves(number, spec.kind, iteration, kept_records, parent, [], parents, ordered):
        print(line)
    return 0


def refuse(message):
    print("new-issue: %s\n%s" % (message, usage()), file=sys.stderr)
    return 2


def refusing(spec, filed=None,*,question=None):
    """new_issue(spec, filed)'s exit code; a Refusal before the create is printed with the usage and is exit 2."""
    try:
        return new_issue(spec, filed,question=question) if question else new_issue(spec, filed)
    except Refusal as error:
        return refuse(str(error))


def local_spec(args):
    """(the Spec of a single run's arguments, 0, "") or (None, the exit code, the text printed on stderr) for the checks
    that make no gh call, in their order: a --iteration option, the Status refusals, a malformed command line, the body
    file, then each input."""
    option = next((arg for arg in args[3:] if arg.casefold().startswith("--iteration")), None)
    if option is not None:
        return None, 2, "new-issue: %s\n%s" % (ITERATION % option, usage())
    if len(args) >= 3 and args[2].casefold() in set_status.REFUSALS and (len(args) == 3 or args[3].startswith("--")):
        return None, 2, set_status.REFUSALS[args[2].casefold()]
    try:
        if len(args) < 3 or not args[0].strip() or args[1] == "-" or args[2] not in SETTABLE:
            raise Malformed()
        found = parse_options(args[3:])
    except Malformed:
        return None, 1, usage()
    try:
        text = state.read_source(args[1])
    except state.UsageError as error:
        return None, 1, "new-issue: %s" % error
    try:
        spec = build_spec(args, found, text)
        check_body(spec.kind, text)
        return spec, 0, ""
    except IdentifierRefusal as error:
        return None, 2, "new-issue: %s" % error
    except Refusal as error:
        return None, 2, "new-issue: %s\n%s" % (error, usage())


NOT_EARLIER = "--parent %s is not an earlier entry of this run (@k names the k-th issue filed before this one)"
MANY_USAGE = ("usage: new-issue.sh --many <file> (a JSON file holding a non-empty array of argument lists, each the "
              "arguments of one single run; a --parent value @k names the issue the k-th entry filed earlier in the "
              "run)")
EARLIER = re.compile(r"@([1-9][0-9]*)")


def read_many(path):
    """(the argument lists, the lookups or None) of the --many file, or None when it can't be read as a non-empty JSON
    array of non-empty lists of strings, or as an object holding `entries` (that array) and `lookups` (an object)."""
    try:
        with open(path, encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError):
        return None
    lookups = None
    if isinstance(found, dict) and set(found) == {"lookups", "entries"} and isinstance(found["lookups"], dict):
        found, lookups = found["entries"], found["lookups"]
    if not isinstance(found, list) or not found:
        return None
    if any(not isinstance(entry, list) or not entry or not all(isinstance(arg, str) for arg in entry)
           for entry in found):
        return None
    return found, lookups


def is_text(value):
    return isinstance(value, str) and value != ""


def is_date(value):
    try:
        datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def bad_project(value):
    """Whether `value` isn't the projectV2 answer of set_status.PROJECT_QUERY: an id, and a field with an id and options
    that each have an id and a name."""
    field = value.get("field") if isinstance(value, dict) else None
    options = field.get("options") if isinstance(field, dict) else None
    return not (is_text(value.get("id") if isinstance(value, dict) else None) and is_text(
        field.get("id") if isinstance(field, dict) else None) and isinstance(options, list) and all(
            isinstance(option, dict) and is_text(option.get("id")) and is_text(option.get("name"))
            for option in options))


def bad_iteration_field(value):
    """Whether `value` isn't the `field` answer of ITERATION_QUERY: an id, and a configuration whose iterations and
    completedIterations each have an id, a title, a start date and a duration in days."""
    configuration = value.get("configuration") if isinstance(value, dict) else None
    lists = [configuration.get(key) if isinstance(configuration, dict) else None
             for key in ("iterations", "completedIterations")]
    return not (is_text(value.get("id") if isinstance(value, dict) else None) and all(
        isinstance(found, list) and all(
            isinstance(each, dict) and is_text(each.get("id")) and is_text(each.get("title"))
            and is_date(each.get("startDate")) and isinstance(each.get("duration"), int)
            and not isinstance(each.get("duration"), bool) for each in found) for found in lists))


LOOKUPS = {"project": (bad_project, "is not the projectV2 answer of the project query (id, field.id and "
                                    "field.options[].id and name)"),
           "iterationField": (bad_iteration_field, "is not the Iteration field answer (id; configuration.iterations[] "
                                                   "and completedIterations[] with id, title, startDate, duration)")}


def lookup_refusal(lookups):
    """The `lookups.<key> <reason>` text for the first lookup that is missing, extra or of the wrong shape, else None."""
    for key, (bad, reason) in LOOKUPS.items():
        if key not in lookups:
            return "lookups.%s is missing" % key
        if bad(lookups[key]):
            return "lookups.%s %s" % (key, reason)
    extra = next((key for key in lookups if key not in LOOKUPS), None)
    return None if extra is None else "lookups.%s is not a lookup (project, iterationField)" % extra


def calendar(field):
    """The iteration IDs, titles, start dates and durations, with duplicate rows counted."""
    return collections.Counter((each["id"], each["title"], each["startDate"], each["duration"])
                               for each in iterations(field))


def verify_iteration_lookup(supplied_field):
    """Read and cache the project's Iteration field, returning exit 2 for a calendar mismatch and 0 for a match."""
    actual = calendar(iteration_field())
    supplied = calendar(supplied_field)
    difference = next(iter((actual - supplied) or (supplied - actual)), None)
    if difference is not None:
        print("new-issue: --many lookups.iterationField does not match the project's Iteration field (%s); "
              "the current iteration comes from the project, and nothing but a Task of a Requirement under work "
              "is placed in it" % difference[1], file=sys.stderr)
        return 2
    return 0


def plain_parents(args, index):
    """(args with each `--parent @k` made a plain number, k of the first or None, the Refusal message or None): the
    number is the smallest that no --blocked-by names, so the local checks see a plain parent. A value that isn't @k
    of an earlier entry (k below `index`, this entry's number) is the message."""
    blockers = {int(value) for option, value in zip(args[3::2], args[4::2]) if option == "--blocked-by"
                and re.fullmatch(r"[1-9][0-9]{0,8}", value)}  # plain_number's grammar; the validator refuses the rest
    placeholder = next(number for number in range(1, len(blockers) + 2) if number not in blockers)
    plain, reference = list(args[:3]), None
    for option, value in zip(args[3::2], args[4::2]):
        if option == "--parent" and value.startswith("@"):
            match = EARLIER.fullmatch(value)
            if match is None or int(match.group(1)) >= index:
                return args, None, NOT_EARLIER % value
            reference = reference or int(match.group(1))
            value = str(placeholder)
        plain += [option, value]
    return plain + list(args[3 + 2 * len(args[4::2]):]), reference, None


def many(path):
    """The exit code of `--many <path>`: every entry checked locally first, then each filed in order with one shared
    lookup of the project IDs and of the Iteration field, stopping at the first exit code that isn't 0. Supplied
    project IDs are reused and a supplied calendar is checked against the project's field before filing."""
    found = read_many(path)
    if found is None:
        print(MANY_USAGE, file=sys.stderr)
        return 1
    entries, lookups = found
    refusal = None if lookups is None else lookup_refusal(lookups)
    if refusal is not None:
        print("%s\nnew-issue: --many %s" % (MANY_USAGE, refusal), file=sys.stderr)
        return 1
    specs = []
    for index, args in enumerate(entries, 1):
        plain, reference, message = plain_parents(args, index)
        if message is not None:
            spec, code, text = None, 2, "new-issue: %s\n%s" % (message, usage())
        else:
            spec, code, text = local_spec(plain)
            # new_issue makes this refusal for a single run before its first gh call; a --many run makes it for every
            # entry up front, on the body local_spec already read, so no earlier entry is created before it.
            refusal = None if spec is None else train_merge_refusal(spec.kind, spec.body)
            if refusal is not None:
                spec, code, text = None, 2, "new-issue: %s\n%s" % (refusal, usage())
        if spec is None:
            print("entry %d: %s" % (index, text), file=sys.stderr)
            return code
        specs.append((spec, reference))
    if lookups is not None:
        code = reported(lambda: verify_iteration_lookup(lookups["iterationField"]))
        if code != 0:
            return code
        set_status.PROJECT_IDS[:] = [lookups["project"]]
    filed = []
    for spec, reference in specs:
        if reference is not None:
            spec = spec._replace(parent=filed[reference - 1])
            if spec.parent in spec.blockers:
                return refuse("--blocked-by %d is a duplicate (of --parent)" % spec.parent)
        code = reported(lambda: refusing(spec, filed))
        if code != 0:
            return code
    return 0


def main(args):
    placement_only=args[:1]==["--check-question-placement"]
    requirement_placement=args[:1]==["--check-requirement-placement"]
    if placement_only or requirement_placement:
        args=args[1:]
    question=None
    if args[:1]==["--product-question"]:
        if len(args)<3 or not re.fullmatch(r"[a-f0-9]{64}",args[1]):
            return refuse("missing worker Question receipt")
        question,args=args[1],args[2:]
    if len(args) == 2 and args[0] == "--many":
        return many(args[1])
    check_only=args[:1]==["--check-only"]
    if check_only:
        args=args[1:]
    spec, code, text = local_spec(args)
    if spec is None:
        print(text, file=sys.stderr)
        return code
    if (question or placement_only) and (spec.kind!="Question" or spec.status!="Asked" or spec.blockers):
        return refuse("product Question filing requires Asked and no proposed dependencies")
    if requirement_placement and (spec.kind!="Requirement" or spec.status!="Todo" or spec.blockers):
        return refuse("planned Requirement needs independent Todo placement")
    if placement_only or requirement_placement:
        def placement():
            try:
                validate_remote(spec)
                iteration,*_=plan_iteration(spec,read_parent(spec.parent))
                if requirement_placement:
                    print(json.dumps(dict(iteration=iteration)))
                return 0
            except Refusal as error:
                return refuse(str(error))
        return reported(placement)
    if check_only:
        refusal=train_merge_refusal(spec.kind,spec.body)
        return refuse(refusal) if refusal else 0
    return reported(lambda: refusing(spec,question=question) if question else refusing(spec))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
