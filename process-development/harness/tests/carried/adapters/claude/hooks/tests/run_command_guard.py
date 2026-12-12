"""Tests for ../command-guard.py, the PreToolUse (Bash) hook core that refuses a typed command which has a script of its
own (#494). Each test runs the core through ../launch.sh, as settings.json does, with CLAUDE_PROJECT_DIR set to a fresh
temporary directory, never the live repository. A row only hands text to the core: no test runs a row's command, so
none writes to any event log. Each TestCase class covers one function of command-guard.py, named in its docstring. The
temp folder, run_raw, run_tool and the payload builder are run_message_times.py's (N1 a).

Usage: python3 -I -B run_command_guard.py
"""
import collections
import contextlib
import importlib.util
import io
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)
launch = os.path.join(hooks, "launch.sh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

TARGET = [launch, "command-guard", "block"]
TIMEOUT = 10
GIT_TIMEOUT = 60  # a row's git reads, one 2-second bound each, run on a loaded machine
VARIABLE = "COMMAND_GUARD_DEADLINE_SECONDS"
LOG = ".plans/state-events.log"
WRITE = "echo x >> " + LOG
LOG_MESSAGE = 'Log events with .claude/scripts/state.sh log "<text>", which stamps the line from the clock.\n'
PR_MESSAGE = "Open PRs with .claude/scripts/open-pr.sh; run it with no arguments for its two forms.\n"
ASSIGNMENT_MESSAGE = ("Blocked by the command guard (#2301): a command may not set a variable (NAME=value cmd, env NAME=value cmd, "
                      "export NAME=value). Pass the value as the script's argument (for example --pool <name>) or read it from "
                      "the script's config file, and run the command with no assignment. Do not retry with a variable prefix.\n")
# A command that hits a route and also sets a variable gets one line: the route's message, a space, the assignment's.
LOG_AND_ASSIGNMENT_MESSAGE = LOG_MESSAGE[:-1] + " " + ASSIGNMENT_MESSAGE
PR_AND_ASSIGNMENT_MESSAGE = PR_MESSAGE[:-1] + " " + ASSIGNMENT_MESSAGE
PAST_DEADLINE = "command-guard hook: check past its deadline; blocking\n"
CHECK_FAILED = "command-guard hook: check failed (exit 1); blocking\n"
# Each form the guard refuses, glued to the operator before it; L holds the log in the rows that use it.
GLUED_FORMS = ("echo x>>" + LOG, "echo x>" + LOG, "tee " + LOG, "tee -a " + LOG, 'echo x>>"$L"', "tee -a ${L}")
OPERATORS = (";", "&&", "||", "|", "&", "\n")
payload = run_message_times.payload

NEW_SCRIPT, EDIT_SCRIPT, STATUS_SCRIPT = ".claude/scripts/new-issue.sh", ".claude/scripts/edit-issue.sh", ".claude/scripts/set-status.sh"
NEW_LINE = "Create issues with %s; run it with no arguments for its usage." % NEW_SCRIPT
EDIT_LINE = "Edit issues with %s; run it with no arguments for its usage." % EDIT_SCRIPT
STATUS_LINE = EDIT_LINE + " Set a Status with %s." % STATUS_SCRIPT
UNQUOTED = "command-guard hook: an unquoted shell expansion can add gh options or words; blocking"
OPTIONS = "command-guard hook: a shell expansion where gh reads options; blocking"
WORDS = "command-guard hook: gh's command words hold a shell expansion; blocking"


def reason(text):
    return "command-guard hook: %s; blocking" % text


def unreadable(why):
    return reason("the GraphQL query isn't readable from the command (%s)" % why)


def graphql(query, flag="-f"):
    return "gh api graphql %s query='%s'" % (flag, query)


MUTATION = "mutation { %s(input: {}) { clientMutationId } }"
# (command, the refusal line) rows of criteria 1 and 2: creation, each form and variant.
CREATE_ROWS = [(command, NEW_LINE) for command in (
    "gh issue create", "gh issue create --title t --body-file b.md", "gh -R o/r issue create", "gh issue -R o/r create",
    "gh issue --repo o/r create -t x", "gh issue create -R o/r", "cd x && gh issue create", "gh issue create 2>&1 | tail -1",
    "gh api repos/o/r/issues -f title=t", "gh api /repos/o/r/issues -f title=t", "gh api repos/o/r/issues/ -f title=t",
    "gh api -X POST repos/o/r/issues", "gh api -X post repos/o/r/issues", "gh api --method=Post repos/o/r/issues",
    "gh api repos/o/r/issues --input in.json", "gh api repos/o/r/issues -F a=1", "gh -R o/r api repos/o/r/issues -f a=b",
    "gh api 'repos/o/r/issues?x=1' -f a=b", "gh api https://api.github.com/repos/o/r/issues -f a=b",
    "gh api repos/{owner}/{repo}/issues -f title=t",
    graphql(MUTATION % "createIssue"), graphql(MUTATION % "createIssue", "-F"),
    graphql(MUTATION % "createIssue", "--raw-field"), graphql(MUTATION % "createIssue", "--field"),
    "gh api graphql -f query='mutation($i: CreateIssueInput!) { createIssue(input: $i) { issue { number } } }'",
    "gh api graphql -f query='mutation M($i: CreateIssueInput!) { createIssue(input: $i) { issue { number } } }'",
    "gh api graphql -f query='mutation { x: createIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='{ viewer { login } } mutation { createIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { ...F } fragment F on Mutation { createIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { ... on Mutation { createIssue(input: {}) { clientMutationId } } }'",
    "gh api graphql -f query='mutation {\n  createIssue(input: {\n    title: \"t\"\n  }) { clientMutationId }\n}'",
    "gh api graphql -f 'query=mutation { createIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -fquery='mutation { createIssue(input: {}) { clientMutationId } }'",
    "gh api graphql --field=query='mutation { createIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { createIssue(input: {}) { clientMutationId } }' -F n=5",
    'echo "$(gh issue create)"', 'echo "x `gh issue create` y"', "echo $(gh issue create)",
    # Copilot r1 on PR #2599: an unquoted backtick pair runs its body, in any place a word can stand
    "gh api graphql -f query='mutation { ...A ...B } fragment A on M { createIssue(input: {}) { x } } "
    "fragment B on M { updateIssue(input: {}) { x } }'",  # the first field visited decides which script is named
    "gh api graphql -f query='mutation { ...A } fragment A on M { ...B ...C } fragment B on M { createIssue(input: {}) { x } } "
    "fragment C on M { updateIssue(input: {}) { x } }'",
    "gh api graphql -f query='mutation { ...A } fragment A on M { ...B createIssue(input: {}) { x } } "
    "fragment B on M { updateIssue(input: {}) { x } }'",
    "echo `gh issue create`", "echo a`gh issue create`b", "echo $(echo `gh issue create`)", "true; echo `gh issue create`",
    "echo `echo a; gh issue create`", "cat <<EOF\n`gh issue create`\nEOF", "echo `gh issue create --title t`")]
EDIT_MUTATIONS = ("updateIssue", "closeIssue", "addSubIssue", "reopenIssue", "removeSubIssue", "addLabelsToLabelable",
                  "removeLabelsFromLabelable", "addBlockedBy", "removeBlockedBy")
# Rows of criteria 3 and 7: raw edits name edit-issue.sh.
EDIT_ROWS = [(command, EDIT_LINE) for command in (
    "gh issue edit 5 --add-label debt", "gh issue edit 5 --body-file b.md", "gh issue close 5", "gh issue reopen 5",
    "gh -R o/r issue close 5", "gh issue -R o/r edit 5 -t x", "gh issue close 5 --comment done",
    "gh api -X PATCH repos/o/r/issues/5 -f state=closed", "gh api repos/o/r/issues/5 -f state=closed",
    "gh api -X PUT repos/o/r/issues/5/labels", "gh api -X POST repos/o/r/issues/5/labels -f 'labels[]=bug'",
    "gh api -X DELETE repos/o/r/issues/5/labels/bug", "gh api -X DELETE /repos/o/r/issues/1/labels/bug/",
    'echo "$(gh issue close 5)"', "echo `gh issue close 5`", "echo x `gh issue edit 5 --add-label a` y",
    "echo $(echo `gh issue close 5`)", "echo `gh api -X PATCH repos/o/r/issues/5 -f state=closed`",
    "echo `gh api graphql -f query='mutation { closeIssue(input: {}) { x } }'`", "cat <<EOF\n`gh issue reopen 5`\nEOF",
    "gh api https://host.example/api/graphql -f query='mutation { closeIssue(input: {}) { x } }'",
    "gh api /graphql -f query='mutation { closeIssue(input: {}) { x } }'",
    "gh api -X POST repos/o/r/issues/5/sub_issues -F sub_issue_id=1", "gh api -X DELETE repos/o/r/issues/5/sub_issue",
    "gh api -X PATCH repos/o/r/issues/5/sub_issues/priority",
    "gh api -X POST repos/o/r/issues/5/dependencies/blocked_by -F issue_id=1",
    "gh api -X DELETE repos/o/r/issues/5/dependencies/blocked_by/6",
    "gh api -X PATCH 'repos/o/r/issues/5?x=1' -f a=b", "gh api -X DELETE https://api.github.com/repos/o/r/issues/5/labels")]
for _mutation in EDIT_MUTATIONS:
    EDIT_ROWS += [(graphql(MUTATION % _mutation, _flag), EDIT_LINE) for _flag in ("-f", "-F", "--raw-field")]
EDIT_ROWS += [(command, EDIT_LINE) for command in (
    "gh api graphql -f query='mutation($id: ID!) { closeIssue(input: {issueId: $id}) { clientMutationId } }' -F id=1",
    "gh api graphql -f query='mutation {\n  updateIssue(input: {id: \"I\", title: \"t\"}) {\n    clientMutationId\n  }\n}'",
    "gh api graphql -f query='mutation M { x: addSubIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { ...F } fragment F on Mutation { closeIssue(input: {}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { ... on Mutation { updateIssue(input: {}) { clientMutationId } } }'",
    "gh api graphql -f query='query { viewer { login } } mutation { updateIssue(input: {}) { clientMutationId } }'")]
STATUS_ROWS = [(command, STATUS_LINE) for command in (
    "gh project item-edit --id x --project-id p --field-id f --single-select-option-id o",
    "gh -R o/r project item-edit --id x",
    graphql(MUTATION % "updateProjectV2ItemFieldValue"), graphql(MUTATION % "clearProjectV2ItemFieldValue"),
    graphql(MUTATION % "clearProjectV2ItemFieldValue", "-F"),
    "gh api graphql -f query='mutation($p: ID!, $i: ID!, $f: ID!) { updateProjectV2ItemFieldValue(input: {projectId: $p, "
    "itemId: $i, fieldId: $f, value: {iterationId: \"x\"}}) { projectV2Item { id } } }'")]
# Criteria 4 and 5: the allowed rows (None), regression guards recorded before and after.
ALLOWED_ROWS = [(command, None) for command in (
    ".claude/scripts/new-issue.sh 'Refuse gh issue create' body.md Todo --kind Task --milestone MVP --label debt "
    "--parent 5 --blocked-by 6",
    ".claude/scripts/new-issue.sh T 'gh issue create.md' Planned --kind Bug --milestone MVP --label bug",
    "bash .claude/scripts/new-issue.sh T b.md Asked --kind Question --milestone MVP --label question --parent 5",
    ".claude/scripts/edit-issue.sh label 5 add debt", ".claude/scripts/edit-issue.sh iteration 5 MVP2",
    ".claude/scripts/edit-issue.sh milestone 5 none", ".claude/scripts/edit-issue.sh sub-issue 5 6",
    ".claude/scripts/set-status.sh 5 Planned", "echo gh issue create", "grep -n 'gh issue create' notes.md",
    "git commit -m 'gh issue close 5'", "cat <<'EOF'\ngh issue create\nEOF", "# gh issue create",
    "gh issue view 5", "gh issue view 5 --json title,body",
    # a backtick pair's words stay on the command that holds it: these name gh only as text, or read
    "echo `date` gh issue create", "echo `date` gh issue close 5", "echo `gh issue view 5`", "echo '`gh issue create`'",
    "echo \\`gh issue create\\`", "echo `gh issue list --state open` done",
    'gh issue view 5 --json "`echo x`"', "gh issue list", "gh issue list --state open --limit 10",
    "gh issue status", "gh issue comment 5 --body hi", "gh issue comment 5 --body 'use `foo` and $HOME'",
    "gh api repos/o/r/issues/1", "gh api 'repos/o/r/issues?state=open'", "gh api -X GET repos/o/r/issues -f state=open",
    "gh api repos/o/r/issues --method GET --input in.json", "gh api repos/o/r/issues/5/comments",
    "gh api repos/o/r/issues/5/comments -f body=x", "gh api -X POST repos/o/r/issues/5/comments -f body=x",
    "gh api -X PATCH repos/o/r/issues/comments/9 -f body=x", "gh api repos/o/r/issues/5/sub_issues",
    "gh api repos/o/r/issues/5/dependencies/blocked_by", "gh api -X POST repos/o/r/issues/5/assignees -f a=b",
    "gh issue create --help", "gh issue create -h", "gh issue edit --help", "gh api --help repos/o/r/issues -f a=b",
    "gh api repos/o/r/issues -f a=b -h", "gh --help issue create", "gh pr view 5", "gh pr list", "gh issue", "gh",
    "gh project view 2", "gh project item-list 2", "gh api graphql -f query='{ viewer { login } }'",
    graphql("query { createIssue }"), graphql("{ updateIssue }"),
    "gh api graphql -f query='query($n: Int!) { repository(owner: \"o\", name: \"r\") { issue(number: $n) { title } } }' "
    "-F n=5",
    "gh api graphql -f query='query { repository(owner: \"o\", name: \"r\") { issue(number: 1) { title } } }'",
    graphql("query { a: repository(owner: \"mutation createIssue\", name: \"r\") { name } }"),
    graphql("query { repository(owner: \"o\", name: \"\"\"mutation { createIssue }\"\"\") { name } }"),
    graphql("# mutation { createIssue(input: {}) { x } }\nquery { viewer { login } }"),
    graphql("query { createIssue: issue(number: 1) { title } }"),
    graphql("query { issue(number: 1) { title closeIssue: body } }"),
    graphql("mutation { addComment(input: {subjectId: \"I\", body: \"x\"}) { clientMutationId } }"),
    graphql("mutation { x: addComment(input: {body: \"mutation { createIssue }\"}) { clientMutationId } }"),
    graphql("mutation { addComment(input: {body: \"updateIssue\"}) { subject { ... on Issue { updateIssue: title } } } }"),
    "gh api graphql -f query='query { viewer { login } }' -f query2=x", "gh api -X POST repos/o/r/releases -f a=b",
    "gh api -X POST repos/o/r/issuesx -f a=b", "gh api -X POST repos/o/r/x/issues -f a=b",
    "gh api -X POST repos/o/r/issues/5x/labels -f a=b",
    # expansion rows of criterion 5: a double-quoted expansion that gh reads as an operand or a value
    'gh api repos/o/r/issues --jq "$J"',
    'gh issue list --search "$S"', 'gh issue view 5 --json "$F"', 'gh issue view 5 --json=title,"$F"',
    "gh api -X GET repos/o/r/issues -f state=open")]
DIAMOND_DEPTH = 22  # a fragment diamond of this depth has 2 ** 22 paths: expanding each takes seconds, visiting each fragment once none
DEADLINE_MARK = 12345.0  # a deadline value no clock reads, to see which deadline each check is given
CPU_BOUND = 1.0  # seconds of CPU the reading of such a document may take (the unfixed expansion takes about 8)


def diamond(kind, leaf, depth=DIAMOND_DEPTH):
    """A GraphQL document of one operation spreading fragment F0, each fragment F<n> spreading F<n+1> twice, and the last
    holding leaf: the same fragment is reachable by 2 ** depth paths."""
    fragments = " ".join("fragment F%d on T { ...F%d ...F%d }" % (n, n + 1, n + 1) for n in range(depth))
    return "%s { ...F0 } %s fragment F%d on T { %s }" % (kind, fragments, depth, leaf)


def diamond_command(kind, leaf):
    return "gh api graphql -f query='%s'" % diamond(kind, leaf)


# Criterion 5's double-quoted expansions that gh reads as an operand or a field value: the issues route doesn't refuse
# them; the ask case for an expansion in an endpoint or a field (#2302) asks, so the hook rows expect that ask.
EXPANDED_READ_ROWS = [(command, None) for command in (
    'gh api "repos/o/r/issues/$N"', 'gh api repos/o/r/issues/1/comments -f body="$B"')]
# Criterion 8: gh commands the guard can't decide fail closed, naming the reason.
FAIL_CLOSED_ROWS = [
    ("gh issue create 'unterminated", reason("can't parse a command that names gh (unterminated single quote)")),
    ('gh api graphql -f query="unterminated', reason("can't parse a command that names gh (unterminated double quote)")),
    ("gh issue close 5 \\", reason("can't parse a command that names gh (trailing backslash)")),
    ("gh api -X POST", reason("gh api has no endpoint")), ("gh api -f title=x", reason("gh api has no endpoint")),
    ("gh api --method", reason("gh option --method has no value")),
    ("gh api repos/o/r/issues -X", reason("gh option -X has no value")),
    ("gh api repos/o/r/issues -f", reason("gh option -f has no value")),
    ("gh -R", reason("gh option -R has no value")), ("gh issue edit 5 --repo", reason("gh option --repo has no value")),
    ("gh api graphql -F n=5", reason("gh api graphql has no query")),
    ("gh api --bogus repos/o/r/issues", reason("unknown gh api option --bogus")),
    ("gh api -z repos/o/r/issues", reason("unknown gh api option -z")),
    ("gh issue -R o/r", reason("gh issue has no subcommand")),
    ("gh project --owner x", reason("gh project has no subcommand")),
    ("gh api graphql -F query=@q.graphql", unreadable("it is read from a file")),
    ("gh api graphql --field query=@q.graphql", unreadable("it is read from a file")),
    ("gh api graphql --input q.json", unreadable("it comes from --input")),
    ('gh api graphql -f query="$Q"', unreadable("it holds a shell expansion; pass it in single quotes")),
    ("gh api graphql -f query=$Q", unreadable("it holds a shell expansion; pass it in single quotes")),
    ('gh api graphql -f query="$(cat q.graphql)"', unreadable("it holds a shell expansion; pass it in single quotes")),
    ('gh api graphql -f "query=mutation { ${OP}(input: {}) { x } }"',
     unreadable("it holds a shell expansion; pass it in single quotes")),
    ('gh api graphql -f query="mutation { `op`(input: {}) { x } }"',
     unreadable("it holds a shell expansion; pass it in single quotes")),
    ('gh api graphql -f "$F" -f query=x', unreadable("a field name holds a shell expansion; pass it in single quotes")),
    ("gh api graphql -f query='query { a(s: \"x) { b } }'", unreadable("unterminated string")),
    ("gh api graphql -f query='query { a(s: \"\"\"x) { b } }'", unreadable("unterminated block string")),
    ("gh api graphql -f query='mutation { createIssue(input: {a: 1}) '", unreadable("unclosed {")),
    ("gh api graphql -f query='mutation { createIssue(input: [1) }'", unreadable("mismatched )")),
    ("gh api graphql -f query='mutashun { x }'", unreadable("unexpected mutashun where a definition must start")),
    ("gh api graphql -f query='mutation { ...Nope }'", unreadable("unknown fragment Nope")),
    ("gh api graphql -f query='mutation { a(b: ?) }'", unreadable("unexpected character '?'")),
    ("gh api graphql -f query=x", unreadable("unexpected x where a definition must start")),
    ("gh api graphql -f query=", unreadable("it is empty")),
    # shell expansions among the words the route decides (plan: Shell expansion anywhere the route decides)
    ("gh api $ARGS", UNQUOTED), ("gh $SUB create", UNQUOTED), ("gh issue view $N", UNQUOTED),
    ("gh api repos/o/r/issues/$N", UNQUOTED), ("gh api `echo repos/o/r/issues`", UNQUOTED),
    ("gh issue view `echo 5`", UNQUOTED), ("gh issue view `echo 5", UNQUOTED), ("echo `gh issue create", NEW_LINE), ("gh issue view 5 `echo --web`", UNQUOTED),
    ("gh api repos/o/r/issues `echo -f` title=x", UNQUOTED), ("gh `echo issue` create", UNQUOTED),
    ("gh api repos/o/r/issues -f title=x $EXTRA", UNQUOTED), ("gh pr view ${N}", UNQUOTED),
    ('gh api -X POST "$ENDPOINT" -f title=x', OPTIONS), ('gh api "$OPT" repos/o/r/issues/123/labels/bug', OPTIONS),
    ('gh issue view "$OPT" 5', OPTIONS), ('gh issue view "$N"', OPTIONS), ('gh api -X POST "repos/o/r/$P" -f title=x', OPTIONS),
    ('gh api -X "$M" repos/o/r/issues', OPTIONS), ('gh issue view 5 --repo "$R"', OPTIONS),
    ('gh pr view "`echo 5`"', OPTIONS), ('gh issue view --"$O" 5', OPTIONS),
    ("cat <<EOF\n$(gh issue view \"$N\")\nEOF", OPTIONS), ('gh issue "$VERB" 5', WORDS), ('gh "$SUB" create', WORDS), ('gh issue "$VERB"', WORDS)]
Result = collections.namedtuple("Result", "code out err")


def core():
    """../command-guard.py as a new module object; it runs nothing at import."""
    spec = importlib.util.spec_from_file_location("command_guard_under_test", os.path.join(hooks, "command-guard.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookCase(run_message_times.HookCase):
    hook = launch
    prefix = "command-guard-tests-"
    Result = Result
    message = LOG_MESSAGE

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.project, ".process"), exist_ok=True)
        with open(os.path.join(self.project, ".process", "project.json"), "w", encoding="utf-8") as file:
            json.dump({"scripts": {"state": ".claude/scripts/state.sh", "openPr": ".claude/scripts/open-pr.sh",
                                   "newIssue": NEW_SCRIPT, "editIssue": EDIT_SCRIPT, "setStatus": STATUS_SCRIPT}}, file)

    def run_bash(self, command, env=None, **fields):
        return self.run_tool("Bash", dict({"command": command}, **fields), target=TARGET, timeout=TIMEOUT, env=env)

    def check_refused(self, rows, err=None):
        for command in rows:
            with self.subTest(row=command):
                self.assert_refused(self.run_bash(command), err=err)

    def check_passed(self, rows):
        for command in rows:
            with self.subTest(row=command):
                self.assert_passed(self.run_bash(command))

    def assert_asked(self, result):
        """Exit 0, nothing on stderr, and exactly one stdout line: the ask decision with a reason."""
        self.assertEqual((0, ""), (result.code, result.err))
        lines = result.out.splitlines()
        self.assertEqual(len(lines), 1, result.out)
        decision = json.loads(lines[0])
        reason = decision["hookSpecificOutput"].pop("permissionDecisionReason")
        self.assertEqual(decision, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}})
        self.assertTrue(reason.strip())

    def check_asked(self, rows):
        for command in rows:
            with self.subTest(row=command):
                self.assert_asked(self.run_bash(command))

    def check_log_and_assignment(self, rows):
        """Each row writes the log and sets a variable: the log message, then the assignment message (#2301)."""
        self.check_refused(rows, err=LOG_AND_ASSIGNMENT_MESSAGE)

    def check_pr_and_assignment(self, rows):
        """Each row opens a PR and sets a variable: the PR message, then the assignment message (#2301)."""
        self.check_refused(rows, err=PR_AND_ASSIGNMENT_MESSAGE)

    def route_refusal(self, command):
        """The message the log and PR routes give a command with the assignment rule off (#2301), or None."""
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project}):
            return core().refusal(command, time.monotonic() + 2.0, assignment_rule=False)

    def check_route_passes(self, rows):
        """No route refuses any row: the rows hold an assignment, which the assignment rule refuses on its own."""
        for command in rows:
            with self.subTest(row=command):
                self.assertIsNone(self.route_refusal(command))

    def check_silent(self, rows):
        """Each (name, stdin bytes) row exits 0 with no output."""
        for name, data in rows:
            with self.subTest(row=name):
                self.assert_passed(self.run_raw(data, target=TARGET, timeout=TIMEOUT))


class TargetsTests(HookCase):
    """targets: a > or >> with any fd number, and tee's operands (AC 1 and 2)."""

    def test_a_redirection_to_the_log_is_refused(self):
        self.check_refused((WRITE, "echo x > " + LOG, "echo x >>" + LOG, "echo x>" + LOG, "echo x 1>> " + LOG,
                            "echo x 2> " + LOG, "echo x 12>>" + LOG, "echo x >> '%s'" % LOG, 'echo x > "%s"' % LOG,
                            "cat <<'EOF' >> %s\nbody\nEOF" % LOG, "grep -c x %s >> %s" % (LOG, LOG),
                            "state.sh log x >> " + LOG, "echo x > other.log >> " + LOG))
        self.check_refused("echo x %d>> %s" % (number, LOG) for number in range(10))

    def test_tee_on_the_log_is_refused(self):
        self.check_refused(("echo x | tee " + LOG, "echo x | tee -a " + LOG, "echo a|tee -a " + LOG,
                            "echo x | tee other.log " + LOG, "echo x | tee %s other.log" % LOG, "sudo tee -a " + LOG,
                            "sudo -n tee -a " + LOG,
                            "/usr/bin/tee " + LOG, "tee --append " + LOG,
                            "env -u gh tee -a " + LOG, "sudo -u gh tee -a " + LOG))  # QA F03

    def test_reads_of_the_log_and_other_words_pass(self):
        self.check_passed(("tail -3 " + LOG, "cat " + LOG, "wc -l < " + LOG, "grep -n -i -E 'a|b' plan.md " + LOG,
                           "cat %s > /tmp/copy" % LOG, "cat %s | tee /tmp/copy" % LOG, "tail %s >> other.log" % LOG,
                           "cat %s 2>&1" % LOG, "echo '>>' " + LOG, "echo '>' " + LOG, "echo tee " + LOG,
                           "echo tee -a " + LOG, "cat < %s >> other.log" % LOG, "tee --help"))


class ResolvedTests(HookCase):
    """resolved: $L and ${L} hold the latest assignment in the command (AC 1, the coaching's recipe)."""

    def test_a_variable_holding_the_log_is_refused(self):
        self.check_log_and_assignment(('L=%s; test -f "$L" && printf "%%s\\n" x >> "$L"' % LOG,
                            'L=%s\ntest -f "$L" && printf x >>"$L"' % LOG, "L=%s; echo x >> $L" % LOG,
                            "L=%s; echo x >> ${L}" % LOG, 'L=%s; echo x | tee -a "$L"' % LOG,
                            'L="%s"; echo x | tee "$L"' % LOG, "L='%s'; echo x > \"$L\"" % LOG,
                            'LOG_9=%s; echo x >> "$LOG_9"' % LOG, 'LOG_9=%s; echo x >> "${LOG_9}"' % LOG,
                            '_l=%s; echo x >> "${_l}"' % LOG, '_l=%s; echo x >> "$_l"' % LOG,
                            'l=%s; echo x >> "$l"' % LOG, 'l=%s; echo x >> "${l}"' % LOG,
                            'export L=%s; echo x >> "$L"' % LOG))

    def test_the_latest_assignment_wins(self):
        self.check_log_and_assignment(('L=other.log; L=%s; echo x >> "$L"' % LOG,
                                       'L=%s; L=other.log; L=%s; echo x >> "$L"' % (LOG, LOG)))
        self.check_route_passes(('L=%s; L=other.log; echo x >> "$L"' % LOG, 'L=%s\nL=other.log\necho x >> "$L"' % LOG))

    def test_other_variable_words_pass(self):
        self.check_route_passes(('echo x >> "$M"', 'L=%s; echo x >> "$M"' % LOG, 'L=other.log; echo x >> "$L"',
                           'L=%s; echo x >> "$L.bak"' % LOG, 'L=%s; echo x >> "${L}.bak"' % LOG,
                           'L=%s; echo x >> "x$L"' % LOG, 'L=%s; echo x >> "$LL"' % LOG,
                           'L=%s; echo x >> "${L"' % LOG, 'L=%s; echo x >> "$L}"' % LOG,
                           'L=%s; echo x >> "{L}"' % LOG, "L=%s; echo x >> L" % LOG))


class QuotedDollarTests(HookCase):
    """A $ that single quotes or a backslash make literal names no variable; a $ that expands still does."""

    SINKS = ("echo x > %s", "echo x >> %s", "echo x | tee %s", "echo x | tee -a %s")

    def test_a_literal_dollar_target_passes(self):
        literals = ("'$L'", "\\$L", "'${L}'", "\\${L}", '"\\$L"', '"\\${L}"', '"$"L', '$"L"', "$''L", "$\\L",
                    '"$\\\n"L', "$\\\n\\L", "$\\\n'L'")
        self.check_route_passes("L=%s; %s" % (LOG, sink % target) for target in literals for sink in self.SINKS)

    def test_an_expanding_dollar_target_is_refused(self):
        expanding = ('"$L"', "$L", "${L}", '"${L}"', "$\\\nL", "$\\\n{L}", "$\\\n\\\nL", "$\\\n\\\n{L}", '"$\\\nL"')
        self.check_log_and_assignment("L=%s; %s" % (LOG, sink % target) for target in expanding for sink in self.SINKS)


class HeredocDelimiterTests(HookCase):
    """A heredoc whose delimiter quotes or escapes a $ ends at its own terminator, so its body is text, not commands."""

    # (delimiter, terminator line) pairs, each delimiter making its $ literal
    DELIMITERS = (("'$L'", "$L"), ("\\$L", "$L"), ("'${L}'", "${L}"), ("\\${L}", "${L}"), ('"\\$L"', "$L"))

    def heredocs(self, body, after):
        return ("L=%s; cat %s%s\n%s\n%s%s" % (LOG, operator, delimiter, body, terminator, after)
                for operator in ("<<", "<<-") for delimiter, terminator in self.DELIMITERS)

    def test_a_body_assigns_nothing(self):
        self.check_log_and_assignment(row for sink in QuotedDollarTests.SINKS
                                      for row in self.heredocs("L=other.log", "\n" + sink % '"$L"'))

    def test_a_write_in_a_body_is_text(self):
        self.check_route_passes(row for sink in QuotedDollarTests.SINKS for row in self.heredocs(sink % '"$L"', ""))


class AssignmentsTests(HookCase):
    """assignments: only the NAME=value words before a program, or a declaration builtin's arguments, assign."""

    def test_an_argument_after_the_program_assigns_nothing(self):
        self.check_route_passes(('L=notes.txt; echo L=%s; printf x >> "$L"' % LOG, 'L=notes.txt; echo L=%s; printf x > "$L"'
                           % LOG, 'L=notes.txt; echo L=%s; echo x | tee "$L"' % LOG,
                           'L=notes.txt; echo L=%s; echo x | tee -a "$L"' % LOG,
                           'L=notes.txt; state.sh log L=%s; printf x >> "$L"' % LOG,
                           'L=notes.txt; sudo L=%s true; printf x >> "$L"' % LOG,
                           'L=notes.txt; env L=%s true; printf x >> "$L"' % LOG,
                           'L=notes.txt; time echo L=%s; printf x >> "$L"' % LOG,
                           'L=notes.txt; time -p echo -n L=%s; printf x >> "$L"' % LOG))

    def test_an_assignment_behind_time_or_command_p_assigns(self):
        writes = ('printf x >> "$L"', 'printf x > "$L"', 'echo x | tee "$L"', 'echo x | tee -a "$L"')
        wrappers = ("time", "time -p", "command -p export", "command -p declare", "command -p readonly",
                    "command -p typeset")
        self.check_log_and_assignment("%s L=%s; %s" % (wrapper, LOG, write) for wrapper in wrappers for write in writes)

    def test_the_words_before_the_program_and_a_declarations_arguments_assign(self):
        self.check_log_and_assignment(('if true; then L=%s; echo x >> "$L"; fi' % LOG, 'M=a L=%s; echo x >> "$L"' % LOG,
                                       '>/dev/null L=%s; echo x >> "$L"' % LOG, 'declare L=%s; echo x >> "$L"' % LOG,
                                       'export -n M L=%s; echo x >> "$L"' % LOG, 'local L=%s; echo x >> "$L"' % LOG,
                                       'readonly L=%s; echo x >> "$L"' % LOG, 'typeset L=%s; echo x >> "$L"' % LOG))


class WritesLogTests(HookCase):
    """writes_log: the target is exactly the word .plans/state-events.log; another path form is a recorded gap (GS-2)."""

    def test_only_the_exact_word_is_the_log(self):
        self.check_route_passes(("echo x >> ./.plans/state-events.log", "echo x >> /repo/.plans/state-events.log",
                           "cd .plans && echo x >> state-events.log", "echo x >> /tmp/state-events.log",
                           "echo x >> %s.bak" % LOG, "echo x >> x" + LOG, "echo x > .plans/other.log",
                           "echo x >> other.log", "echo x | tee -a other.log", "echo x | tee ./" + LOG,
                           'L=./%s; echo x >> "$L"' % LOG, "echo x >> .PLANS/STATE-EVENTS.LOG"))


class GhCommandTests(HookCase):
    """gh_command: gh's first two words that aren't options, -R and --repo taking a value; `pr create` is refused in
    any option position, and `gh stack submit`, also the push command, passes (#495 AC 1 and 4, D14 revised)."""

    def test_gh_pr_create_in_any_option_position_is_refused(self):
        self.check_refused(("gh pr create", "gh pr create --base main --title t --body-file b.md",
                            "gh pr create --fill", "gh -R o/r pr create", "gh pr -R o/r create",
                            "gh pr --repo o/r create", "gh --repo o/r pr -R o/r create", "/opt/homebrew/bin/gh pr create",
                            "sudo -n gh pr create", "cd x && gh pr create",
                            "gh pr create 2>&1 | tail -1"), err=PR_MESSAGE)
        self.check_pr_and_assignment(("GH_REPO=o/r gh pr create",))
        # QA F01: gh reads any option word without an attached value, other than its boolean options, as taking the
        # next word, wherever it stands before the command words.
        self.check_refused(("gh pr --title t create", "gh pr -t t create", "gh pr --body b create",
                            "gh pr --base main create", "gh pr -B main create", "gh pr --head topic create",
                            "gh --title t pr create", "gh pr --title=t create", "gh pr -tt create"), err=PR_MESSAGE)
        # QA F02: Bash's $'…' and $"…" quoting, decoded as Bash decodes it.
        self.check_refused(("gh pr $'create'", "gh $'pr' create", "$'gh' pr create", "gh pr cr$'eate'",
                            "gh pr $'cr\\x65ate'", "gh pr $'cr\\145ate'", 'gh pr $"create"'), err=PR_MESSAGE)
        # QA F03: a prefix option's value is consumed whatever program it names.
        self.check_refused(("env -u gh gh pr create", "sudo -u gh gh pr create", "env -u export gh pr create"),
                           err=PR_MESSAGE)
        # QA F05: a help option that is another option's value is no help request.
        self.check_refused(("gh pr create --title --help", "gh pr create -t -h", "gh pr create --body --help"),
                           err=PR_MESSAGE)

    def test_other_gh_commands_pass(self):
        self.check_passed(("gh pr view 5", "gh pr list --state open", "gh pr edit 5 --title create", "gh pr checks 5",
                           "gh create pr", "gh repo create o/r", "gh -R pr create x", "gh pr -R create view",
                           "gh pr merge 5 --squash", "gh", "gh pr", "gh --version", "gh pr --title create view",
                           "env -u gh pr create", "gh pr $'view' 5", "gh pr 'create'x",
                           "gh -- pr create", "gh pr -- create", "gh -- x pr create", "gh pr -- x create"))  # gh 2.103.3: "unknown command" after --
        # QA F05: help options, in any position, print usage and create nothing.
        self.check_passed(("gh pr create --help", "gh pr create -h", "gh pr --help create", "gh --help pr create",
                           "gh pr create --draft --help", "gh pr create --title t -h",
                           "gh api --help repos/o/r/pulls -f a=b", "gh api repos/o/r/pulls -f a=b -h"))

    def test_gh_stack_submit_passes(self):
        self.check_passed(("gh stack submit", "gh stack submit --auto --open", "gh -R o/r stack submit",
                           "gh stack -R o/r submit", "cd x && gh stack submit --auto"))


class ApiRequestTests(HookCase):
    """api_request: the method real gh 2.103.3 sends (ghprobe/method.py): the last -X or --method in any case, or else
    POST when a -f, -F, --raw-field, --field or --input is given; another value option's value is no path (AC 1)."""

    def test_a_post_to_pulls_is_refused(self):
        self.check_refused(("gh api repos/o/r/pulls -f title=t", "gh api repos/o/r/pulls --input in.json",
                            "gh api repos/o/r/pulls -F a=1", "gh api repos/o/r/pulls --raw-field a=b",
                            "gh api repos/o/r/pulls --field=a=b", "gh api -fa=b repos/o/r/pulls",
                            "gh api -X POST repos/o/r/pulls", "gh api -X post repos/o/r/pulls",
                            "gh api -XPOST repos/o/r/pulls", "gh api -X=POST repos/o/r/pulls",
                            "gh api -iXPOST repos/o/r/pulls", "gh api --method=POST repos/o/r/pulls",
                            "gh api --method post repos/o/r/pulls", "gh api -X GET -X POST repos/o/r/pulls",
                            "gh api -H X:1 repos/o/r/pulls -f a=b", "gh api -q .x repos/o/r/pulls -f a=b -i",
                            "gh api --jq .x repos/o/r/pulls -f a=b", "gh api -fX=1 repos/o/r/pulls",
                            "gh api -f a=b -H X:1 repos/o/r/pulls", "gh api --silent repos/o/r/pulls -f a=b"),
                           err=PR_MESSAGE)
        others = (("-H", "X:1"), ("--header", "X:1"), ("-q", ".x"), ("--jq", ".x"), ("-t", "{{.x}}"),
                  ("--template", "{{.x}}"), ("-p", "corsair"), ("--preview", "corsair"), ("--cache", "1h"),
                  ("--hostname", "github.com"))
        self.check_refused(["gh api %s %s repos/o/r/pulls -f a=b" % pair for pair in others], err=PR_MESSAGE)

    def test_a_get_or_another_method_passes(self):
        self.check_passed(("gh api repos/o/r/pulls", "gh api repos/o/r/pulls --method GET -f state=open",
                           "gh api -f a=b -X GET repos/o/r/pulls", "gh api -X POST -X get repos/o/r/pulls",
                           "gh api -X PATCH repos/o/r/pulls", "gh api --paginate repos/o/r/pulls",
                           "gh api repos/o/r/pulls -H X:1", "gh api --method=GET repos/o/r/pulls --input in.json"))


class ApiPostTests(HookCase):
    """api_post: a `gh api` POST to exactly repos/<o>/<r>/pulls, with or without a leading /; any other path passes,
    /pulls/N/reviews included (AC 1 and 2)."""

    def test_the_pulls_collection_is_refused(self):
        self.check_refused(("gh api /repos/o/r/pulls -F a=1", "gh api repos/{owner}/{repo}/pulls -f a=b",
                            "gh -R o/r api repos/o/r/pulls -f a=b", "gh --repo o/r api -X POST repos/a-b/c.d/pulls"),
                           err=PR_MESSAGE)

    def test_the_collection_with_a_trailing_slash_or_a_query_is_refused(self):
        self.check_refused(("gh api repos/o/r/pulls/ -f a=b", "gh api 'repos/o/r/pulls?x=1' -f a=b",
                            "gh api -X POST '/repos/o/r/pulls/?state=open'", "gh api 'repos/o/r/pulls?' -f a=b"),
                           err=PR_MESSAGE)
        # QA F04: gh drops the #fragment and the ?query from the path it sends; an absolute URL sends its own path.
        self.check_refused(("gh api -X POST 'repos/o/r/pulls#fragment'", "gh api -X POST 'repos/o/r/pulls#'",
                            "gh api -X POST 'repos/o/r/pulls/#fragment'", "gh api -X POST 'repos/o/r/pulls#frag?x=1'",
                            "gh api -X POST 'repos/o/r/pulls?x=1#fragment'",
                            "gh api -X POST https://api.github.com/repos/o/r/pulls",
                            "gh api -X $'POST' repos/o/r/pulls", "gh api -X POST $'repos/o/r/pulls'"), err=PR_MESSAGE)

    def test_other_paths_and_commands_pass(self):
        self.check_passed(("gh api repos/o/r/pulls/5/reviews -f event=APPROVE",
                           "gh api /repos/o/r/pulls/5/reviews -f a=b", "gh api -X POST 'repos/o/r/pulls/5/reviews?x=1'",
                           "gh api -X POST 'repos/o/r/pulls/5?x=1'", "gh api -X POST 'repos/o/r/pullsx?x=1'",
                           "gh api -X POST repos/o/r/pulls/5/comments", "gh api -X POST repos/o/r/x/pulls",
                           "gh api -X POST repos/o/pulls", "gh api -X POST xrepos/o/r/pulls",
                           "gh api -X POST repos/o/r/pullsx", "gh api -X POST repos/o/r/releases",
                           "gh api graphql -f query='{ viewer { login } }'", "gh api - repos/o/r/pulls -f a=b",
                           "gh browse repos/o/r/pulls -f a=b", "gh pr view api repos/o/r/pulls -f a=b",
                           "gh api -X POST repos//r/pulls", "gh api -X POST repos/o//pulls"))  # QA F07
        # QA F04: the pulls text sits in the query or fragment, so gh sends another path.
        self.check_passed(("gh api -X POST 'repos/o/r?foo=/pulls'", "gh api -X POST 'repos/o/r#fragment/pulls'",
                           "gh api -X POST 'repos/o?foo/r/pulls'", "gh api -X POST 'repos/o/r?foo=/pulls?x=1'",
                           "gh api -X POST https://api.github.com/repos/o/r/pulls/5/reviews"))


MUTATION = 'mutation{createPullRequest(input:{baseRefName:"main",headRefName:"h",repositoryId:"R",title:"t"}){pullRequest{number}}}'
READ_QUERY = "query{viewer{login}}"


class GraphqlTests(HookCase):
    """graphql_creates_pr: a `gh api graphql` call whose request can submit createPullRequest is refused naming
    open-pr.sh, failing closed (#2340 criterion 12): inline, in a query file, in an --input JSON body (read after
    decoding) and in another field file; a read query passes. The hook can't know the command's folder, so a request
    file is read only by an absolute path and a relative one refuses (QA F1); the files live in self.tmp."""

    def write(self, name, text, mode="w"):
        """Writes the file `name` in self.tmp and returns its absolute path."""
        with open(os.path.join(self.tmp, name), mode, **({} if "b" in mode else {"encoding": "utf-8"})) as file:
            file.write(text)
        return self.at(name)

    def at(self, name):
        return os.path.join(self.tmp, name)

    def test_an_inline_mutation_is_refused(self):
        self.check_refused(("gh api graphql -f query='%s'" % MUTATION, "gh api graphql -F query='%s'" % MUTATION,
                            "gh api graphql --raw-field query='%s'" % MUTATION,
                            "gh api graphql --field query='%s'" % MUTATION,
                            "gh api graphql --field=query='%s'" % MUTATION, "gh api graphql -fquery='%s'" % MUTATION,
                            "gh api graphql -f owner=o -f query='%s' -f name=n" % MUTATION,
                            "gh api /graphql -f query='%s'" % MUTATION), err=PR_MESSAGE)

    def test_a_query_file_with_the_mutation_is_refused(self):
        path = self.write("m.graphql", MUTATION)
        self.check_refused(("gh api graphql -F query=@" + path, "gh api graphql --field query=@" + path,
                            "gh api graphql --field=query=@" + path, "gh api graphql -f owner=o -F query=@" + path),
                           err=PR_MESSAGE)

    def test_another_field_file_with_the_mutation_is_refused(self):
        path = self.write("other.txt", MUTATION)
        self.check_refused(("gh api graphql -f query=x -F extra=@" + path,), err=PR_MESSAGE)

    def test_an_input_body_with_the_mutation_is_refused(self):
        body = self.write("body.json", json.dumps({"query": MUTATION}))
        escaped = self.write("escaped.json", '{"query": "mutation{create\\u0050ullRequest(input:{})}"}')
        nested = self.write("nested.json", json.dumps({"a": [{"b": {"c": MUTATION}}]}))
        self.check_refused(("gh api graphql --input " + body, "gh api graphql --input " + escaped,
                            "gh api graphql --input " + nested, "gh api graphql --input=" + body), err=PR_MESSAGE)

    def test_a_request_that_cant_be_inspected_is_refused(self):
        bad = self.write("bad.json", "this is not JSON mutation{}")
        latin = self.write("latin.json", b'{"query": "\xff"}', "wb")
        big = self.write("big.json", json.dumps({"query": "x" * (1024 * 1024 + 1)}))
        big_query = self.write("big.graphql", "x" * (1024 * 1024 + 1))
        deep = self.write("deep-invalid.json", "[" * 100000 + "]" * 99999)
        os.mkdir(self.at("folder.json"))
        self.check_refused(("gh api graphql --input " + bad, "gh api graphql --input -",
                            "gh api graphql --input " + self.at("missing.json"), "gh api graphql --input " + latin,
                            "gh api graphql --input " + big, "gh api graphql --input " + deep,
                            "gh api graphql --input " + self.at("folder.json"),
                            "gh api graphql -F query=@" + self.at("missing.graphql"),
                            "gh api graphql -F query=@-", "gh api graphql -F query=@" + big_query,
                            "gh api graphql -F query=@" + self.at("folder.json")), err=PR_MESSAGE)
# G5: L618-L619 -> L620 L620-L628
    def test_a_deep_array_without_a_query_is_refused(self):
        # The hook runs this interpreter. Some decoders can read the array iteratively;
        # others refuse it before the hook can examine its strings.
        document = "[" * 100000 + "]" * 100000
        path = self.write("deep.json", document)
        try:
            json.loads(document)
        except RecursionError:
            expected = PR_MESSAGE
        else:
            expected = unreadable("it comes from --input") + "\n"
        self.check_refused(("gh api graphql --input " + path,), err=expected)

    def test_a_relative_request_file_is_refused_even_when_the_hooks_folder_holds_a_benign_one(self):
        """The hook can't know the command's folder (QA F1): gh may read another file by the same name."""
        self.write("benign.graphql", READ_QUERY)
        self.write("benign.json", json.dumps({"query": READ_QUERY}))
        self.check_refused(("cd sub && gh api graphql -F query=@benign.graphql", "gh api graphql -F query=@benign.graphql",
                            "gh api graphql --field query=@./benign.graphql",
                            "gh api graphql -F query=@sub/benign.graphql", "gh api graphql -F query=@../benign.graphql",
                            "gh api graphql -f query=x -F extra=@benign.graphql", "gh api graphql --input benign.json",
                            "gh api graphql --input=benign.json", "gh api graphql --input ./benign.json",
                            "cd sub && gh api graphql --input benign.json"), err=PR_MESSAGE)

    def test_a_read_query_passes(self):
        """Inline read queries pass; #2314 refuses missing or malformed queries before case E."""
        literal = self.write("literal.txt", MUTATION)
        self.check_passed(("gh api graphql -f query='%s'" % READ_QUERY,
                           "gh api graphql --help", "gh api repos/o/r/pulls/5/reviews -f body=createPullRequest",
                           "gh api graphql -f query='%s' --method GET" % READ_QUERY))
        self.check_refused(("gh api graphql -f owner=o -f name=n -F number=3",
                            "gh api graphql -f note=@" + literal), err=reason("gh api graphql has no query") + "\n")
        self.check_refused(("gh api graphql -f query=@m.graphql",),
                           err=unreadable("unexpected character '.'") + "\n")

    def test_a_read_past_the_deadline_refuses_without_reading_the_file(self):
        """The 2-second deadline is checked before each file read (QA F2): a past deadline refuses, a live one reads."""
        module = core()
        read = self.write("read.graphql", READ_QUERY)
        body = self.write("read.json", json.dumps({"query": READ_QUERY}))
        for name, args in (("a query file", ["api", "graphql", "-F", "query=@" + read]),
                           ("an --input body", ["api", "graphql", "--input", body])):
            with self.subTest(row=name, deadline="live"):
                self.assertFalse(module.graphql_creates_pr(args, time.monotonic() + 100))
            with self.subTest(row=name, deadline="past"), \
                    unittest.mock.patch.object(module.hookio, "open_regular", return_value=None) as opened:
                self.assertTrue(module.graphql_creates_pr(args, time.monotonic() - 1))
                opened.assert_not_called()

    def test_a_command_checked_past_the_deadline_that_reads_a_file_refuses(self):
        read = self.write("read.graphql", READ_QUERY)
        env = dict(self.env, **{VARIABLE: "0"})
        self.assert_refused(self.run_bash("gh api graphql -F q=@" + read, env=env), err=PAST_DEADLINE)

    def test_text_that_only_names_the_mutation_passes(self):
        self.check_passed(("echo gh api graphql -f query='%s'" % MUTATION, "grep -n createPullRequest x.py",
                           "gh issue list --search createPullRequest"))


class OpensPrTests(HookCase):
    """opens_pr: only gh's own command in the shell text is refused; open-pr.sh, whose gh pr create --base main runs
    inside the script, and text that only names gh pass (AC 1 and 3)."""

    def test_open_pr_sh_and_text_that_names_gh_pass(self):
        self.check_passed((".claude/scripts/open-pr.sh 495 '[tooling] Refuse a top-level gh pr create' body.md",
                           ".claude/scripts/open-pr.sh 2340 '[tooling] t' body.md",
                           ".claude/scripts/open-pr.sh --review '[performance review] Record review #92 coaching' b.md",
                           "bash .claude/scripts/open-pr.sh", "open-pr.sh", "echo gh pr create",
                           "grep -n 'gh pr create' .claude/scripts/open_pr.py", "cat <<'EOF'\ngh pr create\nEOF",
                           "git commit -m 'gh pr create'", "# gh pr create", "echo gh api repos/o/r/pulls -f a=b",
                           "ghx pr create"))

    def test_each_operator_glued_to_each_refused_form_is_refused(self):
        forms = ("gh pr create", "gh pr -R o/r create", "gh api repos/o/r/pulls -f a=b",
                 "gh api -XPOST /repos/o/r/pulls")
        self.check_refused(["true%s%s" % (operator, form) for operator in OPERATORS for form in forms], err=PR_MESSAGE)

    def test_the_log_route_comes_first(self):
        self.check_refused(("gh pr create >> " + LOG, "gh api repos/o/r/pulls -f a=b 2> " + LOG))


class RefusalTests(HookCase):
    """refusal: every simple command of the text is checked, and quoted text and the state.sh commands pass (AC 1, 2)."""

    def test_each_operator_glued_to_each_refused_form_is_refused(self):
        rows = ["L=%s;true%s%s" % (LOG, operator, form) for operator in OPERATORS for form in GLUED_FORMS]
        self.check_log_and_assignment(rows)

    def test_a_write_in_a_group_or_after_an_assignment_with_equals_is_refused(self):
        self.check_refused(("(%s)" % WRITE, "{ %s; }" % WRITE, "if true; then %s; fi" % WRITE, WRITE + "; true"))
        self.check_log_and_assignment(("x=$(%s)" % WRITE, "A=b=c; " + WRITE))

    def test_a_route_message_is_followed_by_the_assignment_message(self):
        """A command that hits the log route or the PR route and also sets a variable gets one line: the route's advice,
        then the rewrite for the assignment (#2301, AC 1 and 7), whichever simple command sets the variable."""
        self.check_log_and_assignment(('L=%s; echo x >> "$L"' % LOG, "export L=%s; echo x | tee -a $L" % LOG,
                                       "S=foo " + WRITE, "A=1 B=2 " + WRITE, "env A=1 tee -a " + LOG, "export A=1; " + WRITE,
                                       WRITE + "; S=foo cmd", WRITE + "\nS=foo cmd", "true && " + WRITE + " && export A=1",
                                       "(S=foo cmd; %s)" % WRITE, "echo $(S=foo cmd) >> " + LOG, "echo x | S=foo tee " + LOG,
                                       "sudo A=1 tee -a " + LOG, "echo `S=foo cmd`; " + WRITE))
        self.check_pr_and_assignment(("GH_REPO=o/r gh pr create", "A=1; gh pr create", "export A=1 && gh pr create",
                                      "S=foo gh pr create --fill", "A=1 B=2 gh pr create", "env GH_REPO=o/r gh pr create",
                                      "sudo A=1 gh pr create", "gh pr create; S=foo cmd", "gh pr create && export A=1",
                                      "gh pr create\nS=foo cmd", "(S=foo cmd; gh pr create)", "echo $(S=foo cmd); gh pr create",
                                      "S=foo gh api repos/o/r/pulls -f a=b", "A=1; gh api -X POST repos/o/r/pulls",
                                      "gh api repos/o/r/pulls -f a=b; S=foo cmd", "env A=1 gh api -X POST repos/o/r/pulls",
                                      "GH_REPO=o/r gh -R o/r pr create"))

    def test_a_route_alone_keeps_its_own_message(self):
        """With no variable set anywhere, a route's message stands alone, an assignment as text or argument included."""
        self.check_refused(("echo S=foo >> " + LOG, "echo x >> %s # S=foo cmd" % LOG, "make A=1 && " + WRITE,
                            "cat <<'EOF' >> %s\nS=foo cmd\nEOF" % LOG))
        self.check_refused(("gh pr create", "gh pr create A=1", "echo S=foo; gh pr create", "gh pr create # S=foo cmd",
                            "gh pr create --title 'S=foo cmd'"), err=PR_MESSAGE)

    def test_a_route_met_before_an_unreadable_rest_still_refuses(self):
        """The text after a route's simple command is read only for assignments; if it can't be split, the route's own
        message (and the assignment message, if one was already met) is the refusal, as before #2301."""
        self.check_refused(("gh pr create; echo 'x", "gh pr create; echo \"x"), err=PR_MESSAGE)
        self.check_pr_and_assignment(("S=foo gh pr create; echo 'x",))
        self.check_log_and_assignment(("S=foo " + WRITE + "; echo 'x",))

    def test_with_the_assignment_rule_off_a_route_gives_only_its_own_message(self):
        """route_refusal is the tests' view of the log and PR routes alone: no assignment message is appended."""
        self.assertEqual(PR_MESSAGE[:-1], self.route_refusal("GH_REPO=o/r gh pr create"))
        self.assertEqual(LOG_MESSAGE[:-1], self.route_refusal("S=foo " + WRITE))
        self.assertIsNone(self.route_refusal("S=foo cmd"))

    def test_the_state_commands_and_text_that_is_no_command_pass(self):
        self.check_passed(('.claude/scripts/state.sh log "QA T5 PASS"', '.claude/scripts/state.sh received "QA T5 PASS"',
                           'state.sh log "wrote >> %s by hand"' % LOG, 'state.sh log "tee -a %s"' % LOG,
                           "cat <<'EOF' > notes.md\n%s\nEOF" % WRITE, "git commit -m 'stop >> %s'" % LOG, "# " + WRITE,
                           "echo '>> %s'" % LOG, "ls", "git status"))
        # QA F06: a lookup names a command and runs nothing; command -p still runs it.
        self.check_passed(("command -v gh pr create", "command -V gh pr create", "command -pv gh pr create",
                           "command -v tee -a " + LOG, "type gh pr create", "which gh"))
        self.check_refused(("command -p gh pr create", "command gh pr create"), err=PR_MESSAGE)


class IssueRouteTests(HookCase):
    """issue_route: the one decision of the issues route (#2314, criteria 1 to 8), on command text and the project's
    script keys. Every row of criteria 4 and 5 is also run through the hook below."""

    def check_decided(self, rows):
        module = core()
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project}):
            for command, line in rows:
                with self.subTest(row=command):
                    self.assertEqual(line, module.issue_route(command))

    def test_creation_routes_are_refused_naming_new_issue_sh(self):
        self.check_decided(CREATE_ROWS)

    def test_edit_routes_are_refused_naming_edit_issue_sh(self):
        self.check_decided(EDIT_ROWS)

    def test_project_field_routes_name_set_status_sh_too(self):
        self.check_decided(STATUS_ROWS)

    def test_the_sanctioned_scripts_and_read_only_commands_are_allowed(self):
        self.check_decided(ALLOWED_ROWS)

    def test_a_command_it_cannot_decide_fails_closed_naming_the_reason(self):
        self.check_decided(FAIL_CLOSED_ROWS)

    def test_a_double_quoted_expansion_read_as_an_operand_or_value_is_not_refused(self):
        self.check_decided(EXPANDED_READ_ROWS)

    def check_quickly(self, command, line):
        """issue_route decides the command as line, in under CPU_BOUND seconds of CPU."""
        module = core()
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project}):
            started = time.process_time()
            found = module.issue_route(command)
            spent = time.process_time() - started
        self.assertEqual(line, found)
        self.assertLess(spent, CPU_BOUND)

    def test_a_deep_fragment_diamond_is_read_in_linear_time(self):
        self.check_quickly(diamond_command("query", "viewer { login }"), None)

    def test_a_mutation_behind_a_deep_fragment_diamond_is_still_refused(self):
        self.check_quickly(diamond_command("mutation", 'updateIssue(input: {}) { clientMutationId }'), EDIT_LINE)
        self.check_quickly(diamond_command("mutation", 'createIssue(input: {}) { clientMutationId }'), NEW_LINE)

    def counted_deadline_checks(self, module, command, raise_at=None):
        """The deadlines given to the checks of the tokenizer and the reader that issue_route makes on the command; a
        TimeoutError is raised by the check numbered raise_at."""
        calls = []

        def check(deadline):
            calls.append(deadline)
            if raise_at is not None and len(calls) == raise_at:
                raise TimeoutError("deadline")

        with unittest.mock.patch.object(module.shell, "check_deadline", check), \
                unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project}):
            module.issue_route(command, DEADLINE_MARK)
        return calls

    def test_the_reader_checks_the_deadline_so_a_document_it_cannot_finish_is_refused(self):
        module = core()
        command = diamond_command("query", "viewer { login }")
        calls = []
        with unittest.mock.patch.object(module.shell, "check_deadline", lambda deadline: calls.append(deadline)):
            for options in ({"substitutions": True}, {"backticks": True}):
                list(module.shell.tokens(command, time.monotonic() + 60, module.LITERAL_DOLLAR, dollar_quotes=True,
                                         marks=module.MARKS, **options))
        tokenizing = len(calls)
        checks = self.counted_deadline_checks(module, command)
        self.assertGreater(len(checks), tokenizing)  # the traversal checks too
        self.assertEqual({DEADLINE_MARK}, set(checks))  # each against the deadline issue_route was given
        # a check past the deadline during the traversal ends the reading with the tokenizer's TimeoutError, which the
        # hook turns into its deadline refusal, never an allow
        with self.assertRaises(TimeoutError):
            self.counted_deadline_checks(module, command, raise_at=tokenizing + 1)


class IssueHookTests(HookCase):
    """The hook on the rows of IssueRouteTests: exit 2 and the refusal line, or exit 0 with nothing written. Without
    the guard the real hook exits 0 for every refusal row (criterion 2's red); the allowed rows are the recorded
    before-and-after runs of criteria 4 and 5."""

    def check_hook(self, rows):
        for command, line in rows:
            with self.subTest(row=command):
                result = self.run_bash(command)
                if line is None:
                    self.assert_passed(result)
                else:
                    self.assert_refused(result, err=line + "\n")

    def test_creation_routes_are_refused_naming_new_issue_sh(self):
        self.check_hook(CREATE_ROWS)

    def test_edit_routes_are_refused_naming_edit_issue_sh(self):
        self.check_hook(EDIT_ROWS)

    def test_project_field_routes_name_set_status_sh_too(self):
        self.check_hook(STATUS_ROWS)

    def test_the_sanctioned_scripts_and_read_only_commands_are_allowed(self):
        self.check_hook(ALLOWED_ROWS)

    def test_a_command_it_cannot_decide_fails_closed_naming_the_reason(self):
        # The PR route precedes the issue route, so unreadable request files get its refusal first.
        pr_files = {"gh api graphql -F query=@q.graphql", "gh api graphql --field query=@q.graphql",
                    "gh api graphql --input q.json"}
        self.check_hook([(command, PR_MESSAGE.rstrip("\n") if command in pr_files else line)
                         for command, line in FAIL_CLOSED_ROWS])

    def test_a_double_quoted_expansion_read_as_an_operand_or_value_is_not_refused(self):
        for command, _ in EXPANDED_READ_ROWS:
            with self.subTest(row=command):
                self.assert_asked(self.run_bash(command))

    def check_cheap(self, command, line):
        """The hook decides the command as line, in under CPU_BOUND seconds of its CPU."""
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        result = self.run_tool("Bash", {"command": command}, target=TARGET, timeout=300)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        if line is None:
            self.assert_passed(result)
        else:
            self.assert_refused(result, err=line + "\n")
        self.assertLess(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, CPU_BOUND + 2)  # + start-up

    def test_a_deep_fragment_diamond_is_read_in_linear_time(self):
        self.check_cheap(diamond_command("query", "viewer { login }"), None)

    def test_a_mutation_behind_a_deep_fragment_diamond_is_still_refused(self):
        self.check_cheap(diamond_command("mutation", 'updateIssue(input: {}) { clientMutationId }'), EDIT_LINE)

    def test_absent_script_keys_keep_the_refusals_without_advice(self):
        with open(os.path.join(self.project, ".process", "project.json"), "w", encoding="utf-8") as file:
            json.dump({"scripts": {}}, file)
        for command, line in (("gh issue create", "Direct issue creation is refused."),
                              ("gh issue close 5", "Direct issue edits are refused."),
                              ("gh project item-edit --id x", "Direct issue edits are refused.")):
            with self.subTest(row=command):
                self.assert_refused(self.run_bash(command), err=line + "\n")


class SetsVariableTests(HookCase):
    """sets_variable (#2301, AC 1): a command whose simple command begins with a variable assignment is refused."""

    def check_exit_refused(self, rows):
        """Each row exits 2 with nothing on stdout, whatever its message."""
        for command in rows:
            with self.subTest(row=command):
                result = self.run_bash(command)
                self.assertEqual((2, ""), (result.code, result.out))

    def test_the_readme_numbers_the_row_of_the_variable_program_case(self):
        """AC 6: every README line that names the S=sed row of cases.json gives its number as run.py counts rows, from 1."""
        command = "S=sed; $S -i 's/a/b/' f.txt"
        with open(os.path.join(here, "cases.json"), encoding="utf-8") as file:
            number = [row[1] for row in json.load(file)].index(command) + 1
        with open(os.path.join(here, "README.md"), encoding="utf-8") as file:
            lines = [line for line in file if command in line]
        numbers = [int(found) for line in lines for found in re.findall(r"(?<![\w-])cases\.json#(\d+)", line)]
        self.assertGreaterEqual(len(numbers), 3)
        self.assertEqual([number] * len(numbers), numbers)

    def test_a_leading_assignment_is_refused(self):
        self.check_exit_refused(("S=foo cmd", "A=1 B=2 cmd", "S=sed; $S -i 's/a/b/' f.txt", "S=foo", "S+=x cmd",
                                 "A[0]=1 cmd", 'S="a b" cmd', "S= cmd", "S=`date` cmd", "S=$(date) cmd"))


    def test_an_equals_in_an_argument_passes(self):
        """AC 2: an = after the program, in quoted text, a heredoc body or a comment, is no assignment."""
        self.check_passed(("git log --format=%H", "gh api -F a=b repos/o/r", "gh api -f query='{viewer{login}}' graphql",
                           "dotnet test --filter FullyQualifiedName=X", "echo A=1", "printf '%s\\n' S=foo",
                           "grep -n 'S=foo cmd' f", 'git commit -m "S=foo cmd"', "make A=1", "cmd --opt=1",
                           "jq '.a=1' f", "python3 -c 'a=1'", "docker ps --filter label=example.sql-pool=x",
                           "cat <<'EOF'\nA=1\nEOF", "# A=1", 'state.sh log "S=foo cmd"',
                           configured_wrapper() + " bash .process/project/test-stream.sh task",
                           'echo "$(date)"', "export -p", "export PATH", "declare -p", "local x", "env cmd",
                           "sudo -u me cmd", "echo A=1 && make B=2"))

    def test_an_equals_after_a_substitution_in_an_argument_passes(self):
        """AC 2: the words after a closed $( ), backtick pair or <( ) are still the arguments of the command that holds
        the substitution, not a new command, so a NAME=value among them is no assignment."""
        self.check_passed(("echo $(date) A=1", "echo `date` A=1", "grep x $(ls) a=b", "echo a$(date) A=1",
                           "echo $(date) env A=1 cmd", "echo $(date) export A=1", "echo $(date) A=1 $(date) B=2",
                           "echo $(echo $(date) A=1) B=2", "echo $(echo `date` A=1) B=2", "diff <(ls) <(ls) A=1",
                           "echo $((1+2)) A=1", "make $(echo x) A=1 B=2", "git log $(git rev-parse HEAD) --format=%H",
                           'echo "$(date)" A=1'))

    def test_a_variable_set_around_a_substitution_is_still_refused(self):
        """A separator after the substitution starts a new command, and an assignment inside it, or before it, is one."""
        self.check_exit_refused(("echo $(date); A=1 cmd", "echo $(date) && A=1 cmd", "echo $(date) | A=1 cmd",
                                 "echo $(date)\nA=1 cmd", "echo $(S=foo cmd) A=1", "echo $(date) $(S=foo cmd)",
                                 "x=$(date) y=2 cmd", "A=1 echo $(date) B=2", "echo `date`; A=1 cmd",
                                 "echo $(date) A=1; B=2 cmd", "diff <(ls) <(S=foo ls)", "echo $(echo $(date) A=1); B=2 cmd",
                                 "echo $(date) A=1 && env B=2 cmd", "echo $((1+2)); A=1 cmd"))

    def test_a_variable_set_after_a_quoted_substitution_is_refused(self):
        """Copilot r1 (4683446904): the substitution a quoted word holds runs after the separator that ends its command, so
        the next command is a new one, not the rest of the command that holds the word."""
        self.check_exit_refused(('echo "$(date)"; A=1 cmd', 'echo "$(date)" && env A=1 cmd', 'echo "`date`"; export A=1',
                                 'echo "$(date)" | A=1 cmd', 'echo "$(date)"\nA=1 cmd', 'echo "$(date)" "$(date)"; A=1 cmd',
                                 'echo "$(echo $(date) A=1)"; B=2 cmd'))

    def test_a_quoted_substitution_with_no_assignment_after_it_passes(self):
        self.check_passed(('echo "$(date)"; echo A=1', 'echo "$(date)" && env cmd', 'echo "`date`"; export -p',
                           'echo "$(echo $(date) A=1)"'))

    def test_a_quoted_parenthesis_inside_a_substitution_does_not_end_it(self):
        """Copilot r1 (4683447066): the pair ends at its own ), so an assignment after a quoted ) in it is still a command."""
        self.check_exit_refused(("echo \"$(printf '%s' ')'; A=1 printf ok)\"",))

    def test_a_substitution_whose_quotes_can_not_be_read_is_refused_never_passed(self):
        self.check_exit_refused(("echo \"$(printf ')\"",))

    def test_an_operand_of_an_env_or_sudo_option_is_no_assignment(self):
        """Copilot r1 (4683447415): the word after a value-taking option of env or sudo is that option's operand."""
        self.check_passed(("env -C A=1 printf ok", "sudo --chdir A=1 printf ok", "sudo --prompt A=1 printf ok",
                           "env -u A=1 printf ok", "sudo -u A=1 printf ok", "sudo env -C A=1 printf ok"))
        self.check_exit_refused(("env -C A=1 B=2 printf ok", "sudo --prompt x A=1 printf ok", "env -i A=1 printf ok"))


class AssignmentRuleTests(HookCase):
    """sets_variable at every position (#2301, AC 5): whitespace, a later simple command, a group, a substitution, a
    backtick and an env or sudo argument are refused with ASSIGNMENT_MESSAGE; quoted text is not a command."""

    def check_assignment_refused(self, rows):
        self.check_refused(rows, err=ASSIGNMENT_MESSAGE)

    def test_leading_whitespace_forms_are_refused(self):
        self.check_assignment_refused(("   S=foo cmd", "\tS=foo cmd", "\nS=foo cmd", " \t\n S=foo cmd", "true\nS=foo cmd",
                                       "true\n\nS=foo cmd"))

    def test_a_later_position_is_refused(self):
        self.check_assignment_refused(("export A=1 && cmd", "export A=1; cmd", "declare A=1; cmd", "cd x && S=foo cmd",
                                       "true; S=foo cmd", "true || S=foo cmd", "ls | S=foo cmd", "ls & S=foo cmd",
                                       "S=foo cmd &", "(S=foo cmd)", "{ S=foo cmd; }", "echo $(S=foo cmd)",
                                       "echo `S=foo cmd`", "echo x; echo `S=foo cmd`", "time S=foo cmd",
                                       "if true; then S=foo cmd; fi", "echo ok && ls | S=foo cmd"))

    def test_env_and_sudo_and_declaration_arguments_are_refused(self):
        self.check_assignment_refused(("env A=1 cmd", "sudo A=1 cmd", "sudo -u me A=1 cmd", "env -u X A=1 cmd",
                                       "true; env A=1 cmd", "true && sudo -n A=1 cmd", "/usr/bin/env A=1 cmd",
                                       "export A=1", "local A=1", "readonly A=1", "typeset A=1", "true; export A=1"))

    def test_a_substitution_inside_double_quotes_is_a_command(self):
        """Bash runs a $( ) or backtick pair in a double-quoted word, so what it holds is a command (QA r1, F8)."""
        self.check_assignment_refused(('echo "$(S=foo cmd)"', 'echo "`S=foo cmd`"', 'x="$(S=foo cmd)"',
                                       'echo "a $(S=foo cmd) b" > out.txt', 'echo "$(true; S=foo cmd)"',
                                       'echo "x" "$(S=foo cmd)"', 'bash -c "echo $(S=foo cmd)"'))

    def test_a_parenthesis_in_a_comment_inside_a_quoted_substitution_does_not_end_it(self):
        """The ) after a # that starts a word is comment text, so the command on the next line still runs (#2458); so is
        a " in such a comment, which opens no string. A # starts a comment after whitespace, a newline and each of ;&|()<>.
        The rows leave out < and >: a # after them is a comment with no redirect target, so Bash runs nothing."""
        starts = tuple('echo "$(printf ok%s# )\n A=1 printenv A)"' % before for before in "\t\n;&|")
        self.check_assignment_refused(('echo "$(printf ok # )\n A=1 printenv A)"', 'echo "$(printf ok # "\n A=1 printenv A)"',
                                       'echo "$(true; (# )\n x) ; A=1 y)"', 'echo "$(true; (x)# )\n A=1 y)"') + starts)

    def test_a_hash_inside_a_word_does_not_hide_the_rest_of_a_quoted_substitution(self):
        """A # inside a word (a#b, $#) or inside a double-quoted string outside any $( ) starts no comment, so the command
        after it on the same line still runs (#2458)."""
        self.check_assignment_refused(('echo "$(echo a#b; A=1 printenv A)"', 'echo "$(echo $#; A=1 printenv A)"',
                                       'echo "a # b"; A=1 printenv A', 'echo "$(printf a\\ #; A=1 printenv A)"'))

    def test_a_hash_inside_a_word_in_a_quoted_substitution_is_no_comment(self):
        """A # inside a word (a#b, $#) is text, so the ) after it still closes the substitution and the text after that
        stays text (#2458)."""
        self.check_passed(('echo "$(echo a#b) A=1 x"', 'echo "$(echo $#) A=1 x"', 'echo "$(printf %s a\\ #)"',
                           'echo "$(printf %s a\\\n#)"', 'echo "$(printf a\\ # ) A=1 x"',
                           'echo "$(echo a ;\\\n# "\n) A=1 x"'))

    def test_a_quoted_literal_inside_a_quoted_substitution_hides_nothing_and_shows_nothing(self):
        """A # ), or " inside single quotes, $'…' or backticks is text, so the command after it on the same line still runs
        (Copilot r2)."""
        self.check_assignment_refused(('echo "$(printf \'%s\' \' # \'; A=1 printf ok)"', 'echo "$(printf \'%s\' \'"\'; A=1 printf ok)"',
                                       'echo "$(printf \'%s\' \')\'; A=1 printf ok)"', 'echo "$(printf $\'%s\' $\'#\\\'\'; A=1 printf ok)"',
                                       'echo "$(printf `echo \'#\'`; A=1 printf ok)"'))

    def test_a_quoted_literal_inside_a_quoted_substitution_is_no_comment_and_no_quote(self):
        """The same literals with no assignment read cleanly and pass (Copilot r2)."""
        self.check_passed(('echo "$(printf \'%s\' \' # \')"', 'echo "$(printf \'%s\' \'"\')"', 'echo "$(printf $\'#\\\'\')"'))

    def test_a_double_quoted_string_inside_a_quoted_substitution_does_not_end_the_word(self):
        """The quotes inside $( ) pair with each other, so the outer word runs on to its own closing quote (#2458)."""
        self.check_assignment_refused(('echo "$(printf "%s" ok; A=1 printenv A)"',))

    def test_a_substitution_in_an_unquoted_heredoc_body_is_a_command(self):
        """Bash expands the body of a heredoc whose delimiter has no quote, so its $( ) and backtick pairs run (QA r2, N4)."""
        self.check_assignment_refused(("cat <<EOF\n$(S=foo cmd)\nEOF", "cat <<EOF\n`S=foo cmd`\nEOF",
                                       "cat <<EOF\nx $(true; S=foo cmd) y\nEOF", "cat <<-EOF\n\t$(S=foo cmd)\n\tEOF",
                                       "cat > f <<EOF\n$(S=foo cmd)\nEOF\nls"))

    def test_a_heredoc_body_that_bash_leaves_as_text_is_no_command(self):
        """A quoted delimiter, an escaped substitution and a body with no assignment stay text (QA r2, N4)."""
        self.check_passed(("cat <<'EOF'\n$(S=foo cmd)\nEOF", 'cat <<"EOF"\n$(S=foo cmd)\nEOF',
                           "cat <<\\EOF\n$(S=foo cmd)\nEOF", "cat <<'EOF'\n`S=foo cmd`\nEOF",
                           "cat <<EOF\n\\$(S=foo cmd)\nEOF", "cat <<EOF\nS=foo cmd\nEOF", "cat <<EOF\n$(echo hi)\nEOF",
                           "cat <<EOF\n`date`\nEOF"))

    def test_quoted_text_and_a_comment_are_no_command(self):
        """Single quotes, an escaped $ or backtick, the text after bash -c, sh -c or eval, a heredoc body and a comment
        stay quoted text; so does a substitution that holds no assignment."""
        self.check_passed(("echo '$(S=foo cmd)'", "echo '`S=foo cmd`'", "echo '\"$(S=foo cmd)\"'", 'echo "\\$(S=foo cmd)"',
                           'echo "\\`S=foo cmd\\`"', 'bash -c "S=foo cmd"', 'sh -c "A=1 B=2 cmd"', 'eval "S=foo cmd"',
                           'echo "$(date)"', 'echo "`date`"', "true; echo 'S=foo cmd'", "cat <<'EOF'\nS=foo cmd\nEOF",
                           "true # S=foo cmd", "true\n# S=foo cmd"))


class AssignmentMessageTests(HookCase):
    """ASSIGNMENT_MESSAGE (#2301, AC 7): the refusal prints one line that names the rewrite, so no retry uses a prefix."""

    def test_the_refusal_names_the_rewrite(self):
        self.check_refused(("S=foo cmd", "env A=1 cmd", "export A=1 && cmd"), err=ASSIGNMENT_MESSAGE)

    def test_the_message_is_one_line_naming_the_argument_and_the_config(self):
        self.assertEqual(1, ASSIGNMENT_MESSAGE.count("\n"))
        for words in ("NAME=value cmd", "env NAME=value cmd", "export NAME=value", "script's argument", "--pool <name>",
                      "config file", "run the command with no assignment", "Do not retry with a variable prefix"):
            with self.subTest(words=words):
                self.assertIn(words, ASSIGNMENT_MESSAGE)


class ReadInputTests(HookCase):
    """read_input: only a call with tool_name exactly Bash and a string command is acted on; all else, unreadable
    input included, exits 0 silently (AC 4, GS-4). Every row carries a write the core would refuse."""

    def test_stdin_that_is_not_a_bash_call_exits_silently(self):
        good = payload("Bash", {"command": WRITE})
        no_input = {name: value for name, value in good.items() if name != "tool_input"}
        rows = [("not JSON", WRITE.encode("utf-8")), ("empty", b""), ("not UTF-8", b"\xff" + WRITE.encode("utf-8")),
                ("nested too deeply", b"[" * 100000), ("tool_input missing", json.dumps(no_input).encode("utf-8"))]
        rows += [("root " + name, json.dumps(root).encode("utf-8"))
                 for name, root in (("array", [good]), ("string", WRITE), ("null", None), ("number", 0))]
        rows += [("tool_input " + name, json.dumps(payload("Bash", value)).encode("utf-8"))
                 for name, value in (("array", [WRITE]), ("string", WRITE), ("null", None), ("number", 0))]
        self.check_silent(rows)

    def test_a_command_that_is_not_a_string_exits_silently(self):
        rows = [("command missing", json.dumps(payload("Bash", {"description": WRITE})).encode("utf-8"))]
        rows += [("command " + name, json.dumps(payload("Bash", {"command": value})).encode("utf-8"))
                 for name, value in (("null", None), ("number", 1), ("array", [WRITE]), ("object", {"a": WRITE}))]
        self.check_silent(rows)

    def test_another_tool_exits_silently(self):
        no_name = payload("Bash", {"command": WRITE})
        del no_name["tool_name"]
        rows = [("missing", json.dumps(no_name).encode("utf-8"))]
        rows += [(repr(name), json.dumps(payload(name, {"command": WRITE})).encode("utf-8"))
                 for name in ("Read", "Write", "Edit", "bash", "Bashx", None)]
        self.check_silent(rows)


class MainTests(HookCase):
    """main: what a call's tool input can hold, the tokenizer's refusal, the 2-second deadline and the core's own
    faults (AC 3 and 4)."""

    def test_every_field_of_a_bash_call_reaches_the_route(self):
        fields = {"description": "x", "timeout": 1000, "run_in_background": True, "dangerouslyDisableSandbox": True,
                  "allowed_domains": ["example.invalid"]}
        self.assert_refused(self.run_bash(WRITE, **fields))
        self.assert_passed(self.run_bash("ls", **fields))

    def test_a_command_outside_the_routes_exits_silently(self):
        self.check_passed(("", "   ", "\n", "echo \ud800", "echo \x00", "echo café", ";", "&&", ">>", "echo x >>"))

    def test_a_command_the_tokenizer_cant_split_asks(self):
        self.check_asked(("echo 'unterminated", 'echo "unterminated', "echo x \\", "%s 'unterminated" % WRITE))

    def test_past_the_deadline_it_refuses(self):
        env = dict(self.env, **{VARIABLE: "0"})
        for name, command in (("a pass row", "ls"), ("a route's row", WRITE), ("can't be split", "echo 'unterminated")):
            with self.subTest(row=name):
                self.assert_refused(self.run_bash(command, env=env), err=PAST_DEADLINE)
        with self.subTest(row="unreadable input takes no deadline"):
            self.assert_passed(self.run_raw(b"not JSON", env=env, target=TARGET, timeout=TIMEOUT))
        with self.subTest(row="a command that isn't a string takes no deadline"):
            self.assert_passed(self.run_bash(1, env=env))

    def test_the_deadline_is_2_seconds_from_the_read(self):
        module = core()
        environ = {name: value for name, value in os.environ.items() if name != VARIABLE}
        data = json.dumps(payload("Bash", {"command": "ls"})).encode("utf-8")
        stdin = unittest.mock.Mock(buffer=io.BytesIO(data))
        with unittest.mock.patch.dict(os.environ, environ, clear=True), \
                unittest.mock.patch.object(module.sys, "stdin", stdin), \
                unittest.mock.patch.object(time, "monotonic", return_value=100.0), \
                unittest.mock.patch.object(module, "refusal", return_value=None) as refusal:
            module.main()
        self.assertEqual(refusal.call_args_list, [unittest.mock.call("ls", 102.0)])

    def test_it_writes_no_file(self):
        # This row checks read-only behavior without any optional configured capability.
        os.unlink(os.path.join(self.project, ".process", "project.json"))
        os.rmdir(os.path.join(self.project, ".process"))
        contents = b"existing transcript\n"
        with open(self.transcript, "wb") as file:
            file.write(contents)
        before = sorted(os.listdir(self.tmp))
        for command in (WRITE, "gh pr create", "gh api repos/o/r/pulls -f a=b", "ls", "echo 'unterminated", 1):
            self.run_bash(command)
        self.run_tool("Read", {"command": WRITE}, target=TARGET, timeout=TIMEOUT)
        self.run_bash("ls", env=dict(self.env, **{VARIABLE: "0"}))
        self.assertEqual(sorted(os.listdir(self.tmp)), before)
        self.assertEqual(os.listdir(self.project), [])
        with open(self.transcript, "rb") as file:
            self.assertEqual(file.read(), contents)

    def test_a_core_that_cant_load_its_library_is_refused_by_the_launcher(self):
        copy = os.path.join(self.tmp, "no-library")
        os.mkdir(copy)
        for name in ("launch.sh", "command-guard.py"):
            shutil.copy2(os.path.join(hooks, name), copy)
        data = json.dumps(payload("Bash", {"command": "ls"})).encode("utf-8")
        result = self.run_raw(data, target=[os.path.join(copy, "launch.sh"), "command-guard", "block"], timeout=TIMEOUT)
        self.assertEqual((result.code, result.out), (2, ""))
        self.assertTrue(result.err.endswith(CHECK_FAILED), result.err)


class BootstrapTests(HookCase):
    """The library bootstrap in command-guard: lib/ is found beside the core's real path, and no bytecode is written."""

    def copy_hooks(self):
        """A copy of the core and lib/ (without bytecode) in the temp folder; returns it."""
        copy = os.path.realpath(os.path.join(self.tmp, "hooks"))
        os.mkdir(copy)
        shutil.copy2(os.path.join(hooks, "command-guard.py"), copy)
        shutil.copytree(os.path.join(hooks, "lib"), os.path.join(copy, "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        return copy

    def run_core(self, *arguments):
        """The arguments run under this interpreter with -I, on a Bash call the core refuses."""
        data = json.dumps(payload("Bash", {"command": WRITE})).encode("utf-8")
        return self.run_raw(data, target=[sys.executable, "-I", *arguments], timeout=TIMEOUT)

    def test_a_linked_core_loads_the_library_beside_its_real_path(self):
        copy = self.copy_hooks()
        link = os.path.join(self.tmp, "link")
        os.mkdir(link)
        os.symlink(os.path.join(copy, "command-guard.py"), os.path.join(link, "command-guard.py"))
        self.assert_refused(self.run_core("-B", os.path.join(link, "command-guard.py")))

    def test_it_writes_no_library_bytecode(self):
        copy = self.copy_hooks()
        code = ("import importlib.util, sys\n"
                "sys.dont_write_bytecode = False\n"
                "spec = importlib.util.spec_from_file_location('__main__', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n")
        self.assert_refused(self.run_core("-c", code, os.path.join(copy, "command-guard.py")))
        self.assertFalse(os.path.exists(os.path.join(copy, "lib", "__pycache__")))


ROOT = os.path.abspath(os.path.join(hooks, "..", "..", "..", ".."))


def configured_wrapper():
    with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as source:
        return json.load(source)["heavyRuns"]["wrapper"]
SETTINGS = os.path.join(ROOT, ".claude", "settings.json")
REMOVED_RULES = (
    "git push * +*", "git push --force*", "git push * --force*", "git push -f *", "git push * -f", "git push * -f *",
    "git push -fu *", "git push -uf *", "gh api *git/refs*", "gh api *protection*", "gh api *actions/*",
    "gh project item-edit *", "gh api *updateProjectV2ItemFieldValue*", "git reset --hard *", "git checkout -- *",
    "git restore --worktree *", "git stash pop *", "git branch -D *", "git branch --delete --force *",
    "git branch -d -f *", "git filter-branch *", "gh api *CLOSED*")
ADDED_RULES = tuple("gh api *%s%s*" % (verb, name) for name in ("BranchProtectionRule", "RepositoryRuleset")
                    for verb in ("create", "update", "delete"))
GIT_ENVIRONMENT = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t",
                       GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@example.invalid")


def bash_globs():
    """The glob of each Bash(...) rule of the live permissions.ask list."""
    with open(SETTINGS, encoding="utf-8") as file:
        rules = json.load(file)["permissions"]["ask"]
    return [rule[len("Bash("):-1] for rule in rules if rule.startswith("Bash(") and rule.endswith(")")]


def rule_matches(glob, command):
    """Claude Code's Bash rule: * matches any text, spaces included (code.claude.com/docs/en/permissions.md, Wildcard
    patterns); a trailing ' *', the only wildcard, also matches the bare command."""
    if glob.endswith(" *") and glob.count("*") == 1:
        return re.fullmatch(re.escape(glob[:-2]) + "( .*)?", command, re.DOTALL) is not None
    return re.fullmatch(".*".join(re.escape(part) for part in glob.split("*")), command, re.DOTALL) is not None


def git(directory, *args):
    """The stdout of a real git run in directory; a failure raises."""
    done = subprocess.run(["git", "-C", directory, *args], env=GIT_ENVIRONMENT, capture_output=True, text=True,
                          check=True)
    return done.stdout.strip()


class Fixture:
    """Real git repositories in a temp folder: bare origin, other and backup; the main checkout on main (two commits);
    linked worktrees task (issue-12-x, two commits ahead of main, upstream origin/issue-12-x), feature (feature-x) and
    detached; branch issue-99-other forked from main~1. The hook only reads them."""

    def __init__(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="command-guard-git-"))
        path = lambda name: os.path.join(self.root, name)
        self.origin, self.other, self.backup = path("origin.git"), path("other.git"), path("backup.git")
        self.main, self.task, self.feature, self.detached = path("main"), path("task"), path("feature"), path("detached")
        for bare in (self.origin, self.other, self.backup):
            git(self.root, "init", "--bare", "-q", "-b", "main", bare)
        git(self.root, "clone", "-q", self.origin, self.main)
        for name in ("a.txt", "b.txt"):
            self.commit(self.main, name)
        git(self.main, "push", "-q", "-u", "origin", "main")
        git(self.main, "remote", "set-head", "origin", "main")
        git(self.main, "branch", "issue-99-other", "main~1")
        git(self.main, "worktree", "add", "-q", "-b", "issue-12-x", self.task, "main")
        for name in ("t1.txt", "t2.txt"):
            self.commit(self.task, name)
        git(self.task, "push", "-q", "-u", "origin", "issue-12-x")
        git(self.main, "worktree", "add", "-q", "-b", "feature-x", self.feature, "main")
        git(self.main, "worktree", "add", "-q", "--detach", self.detached, "main")
        git(self.task, "push", "-q", self.other, "issue-12-x")
        git(self.other, "symbolic-ref", "HEAD", "refs/heads/issue-12-x")
        git(self.task, "push", "-q", self.backup, "main", "issue-12-x")

    def commit(self, directory, name):
        with open(os.path.join(directory, name), "w", encoding="utf-8") as file:
            file.write(name)
        git(directory, "add", name)
        git(directory, "commit", "-q", "-m", name)

    def remove(self):
        shutil.rmtree(self.root, ignore_errors=True)

    @contextlib.contextmanager
    def config(self, *pairs, add=False):
        """Each (key, value) set in the task worktree's repository (added to the existing values with add), and put back."""
        saved = []
        for key, value in pairs:
            old = subprocess.run(["git", "-C", self.task, "config", "--get-all", key], env=GIT_ENVIRONMENT,
                                 capture_output=True, text=True).stdout.splitlines()
            saved.append((key, old))
            git(self.task, "config", "--add" if add else "--replace-all", key, value)
        try:
            yield
        finally:
            for key, old in saved:
                subprocess.run(["git", "-C", self.task, "config", "--unset-all", key], env=GIT_ENVIRONMENT)
                for value in old:
                    git(self.task, "config", "--add", key, value)

    @contextlib.contextmanager
    def unset(self, key):
        old = git(self.task, "config", "--get", key)
        git(self.task, "config", "--unset", key)
        try:
            yield
        finally:
            git(self.task, "config", key, old)

    @contextlib.contextmanager
    def ref(self, directory, *create, undo):
        """A git command run in directory (a branch or tag made), and its undo command run afterwards."""
        git(directory, *create)
        try:
            yield
        finally:
            git(directory, *undo)

    @contextlib.contextmanager
    def origin_head(self, branch):
        git(self.origin, "symbolic-ref", "HEAD", "refs/heads/" + branch)
        try:
            yield
        finally:
            git(self.origin, "symbolic-ref", "HEAD", "refs/heads/main")


class AskCase(HookCase):
    """A hook case that decides each row by the live ask list and the hook: a harmful row asks when a kept rule matches
    or the hook prints the ask line; a routine row passes only when no rule matches and the hook is silent."""

    def run_in(self, command, cwd):
        data = dict(payload("Bash", {"command": command}), cwd=cwd)
        if cwd is None:
            del data["cwd"]
        return self.run_raw(json.dumps(data).encode("utf-8"), target=TARGET, timeout=GIT_TIMEOUT)

    def check_routine(self, rows, cwd=None):
        for command in rows:
            with self.subTest(row=command):
                self.assertEqual([glob for glob in bash_globs() if rule_matches(glob, command)], [])
                self.assert_passed(self.run_in(command, cwd))

    def check_harmful(self, rows, cwd=None):
        for command in rows:
            with self.subTest(row=command):
                result = self.run_in(command, cwd)
                if not any(rule_matches(glob, command) for glob in bash_globs()):
                    self.assert_asked(result)

    def check_hook_asks(self, rows, cwd=None):
        for command in rows:
            with self.subTest(row=command):
                self.assert_asked(self.run_in(command, cwd))

    def check_hook_refused(self, rows, cwd=None):
        """Each row is refused, not asked: #2314's issues route comes before the ask cases (exit 2, a line on stderr)."""
        for command in rows:
            with self.subTest(row=command):
                result = self.run_in(command, cwd)
                self.assertEqual((2, ""), (result.code, result.out))
                self.assertTrue(result.err.strip())


class GitCase(AskCase):
    """An AskCase with a Fixture built once for the class."""

    @classmethod
    def setUpClass(cls):
        cls.fixture = Fixture()
        cls.addClassCleanup(cls.fixture.remove)


class SettingsAskListTests(HookCase):
    """The live permissions.ask list: 22 rules removed, 6 added, the rest kept (criteria 5, 6, 9, 11)."""

    def test_the_removed_rules_are_gone_and_the_added_ones_stand(self):
        globs = bash_globs()
        self.assertEqual([glob for glob in REMOVED_RULES if glob in globs], [])
        self.assertEqual([glob for glob in ADDED_RULES if glob not in globs], [])

    def test_the_list_holds_88_rules_without_repeats(self):
        with open(SETTINGS, encoding="utf-8") as file:
            rules = json.load(file)["permissions"]["ask"]
        self.assertEqual((len(rules), len(set(rules))), (88, 88))


class KeptRulesTests(AskCase):
    """Every other ask rule still matches its harmful example (criteria 5, 6 and 9)."""

    def test_a_kept_rule_matches_each_row(self):
        rows = ("git push origin main", "git push origin feature:main", "git push origin HEAD:refs/heads/main",
                "git push origin --delete issue-1-x", "git push -d origin x", "git push origin :refs/heads/x",
                "git push origin :issue-1-x", "git push origin :main", "git push --mirror origin", "git update-ref -d x",
                "git tag -d v1", "gh issue close 5", "gh issue delete 5", "gh issue transfer 5 o/r", "gh pr merge 5",
                "gh pr close 5", "gh stack merge", "gh stack unstack", "gh repo delete o/r", "gh repo edit o/r",
                "gh release create v1", "gh release delete v1", "gh release edit v1", "gh release upload v1 f",
                "gh secret set X", "gh secret delete X", "gh variable set X", "gh ruleset list", "gh label delete x",
                "gh workflow run ci.yml", "gh run cancel 1", "gh run rerun 1", "gh run delete 1", "gh cache delete 1",
                "gh auth login", "gh auth logout", "gh auth refresh", "gh auth token", "git clean -fd",
                "git gc --prune=now", "git reflog expire --all", "git stash clear", "git stash drop 1",
                "git filter-repo --path x", "git checkout .", "git checkout -f x", "git switch -f x",
                "git switch --discard-changes x", "git worktree remove --force x", "git worktree remove -f x",
                "docker system prune -f", "docker volume prune -f", "docker container prune -f",
                "docker image prune -a", "gh project delete 1", "gh project item-delete 1", "gh project field-delete 1",
                "gh api repos/o/r -X DELETE", "gh api repos/o/r -XDELETE", "gh api repos/o/r --method DELETE",
                "gh api repos/o/r --method=DELETE", "gh api repos/o/r -X PUT", "gh api repos/o/r -XPUT",
                "gh api repos/o/r --method PUT", "gh api repos/o/r --method=PUT", "gh api repos/o/r -f state=closed",
                "gh api repos/o/r -F state=closed", "gh api repos/o/r --field state=closed",
                "gh api repos/o/r --raw-field state=closed",
                "gh api repos/o/r/branches/main/protection -X PUT --input p.json",
                "gh api repos/o/r/branches/main/protection -X DELETE")
        for command in rows:
            with self.subTest(row=command):
                self.assertTrue(any(rule_matches(glob, command) for glob in bash_globs()))

    def test_a_named_mutation_matches_a_kept_or_added_rule(self):
        names = ("closeIssue", "deleteIssue", "transferIssue", "closePullRequest", "mergePullRequest", "updateRef",
                 "deleteRef", "deleteProjectV2", "archiveProjectV2Item", "deleteLabel", "createBranchProtectionRule",
                 "updateBranchProtectionRule", "deleteBranchProtectionRule", "createRepositoryRuleset",
                 "updateRepositoryRuleset", "deleteRepositoryRuleset")
        for name in names:
            command = "gh api graphql -f query='mutation { %s(input: {id: \"I\"}) { clientMutationId } }'" % name
            with self.subTest(row=name):
                self.assertTrue(any(rule_matches(glob, command) for glob in bash_globs()))

    def test_a_read_naming_the_protection_types_matches_no_rule(self):
        reads = ("gh api graphql -f query='query { repository(owner:\"o\",name:\"r\") { branchProtectionRules(first:5)"
                 " { nodes { pattern } } rulesets(first:5) { nodes { name } } } }'",
                 "gh api graphql -f query='query { node(id:\"I\") { ... on BranchProtectionRule { pattern } "
                 "... on RepositoryRuleset { name } } }'")
        for command in reads:
            with self.subTest(row=command):
                self.assertEqual([glob for glob in bash_globs() if rule_matches(glob, command)], [])


class RuleMatchesTests(HookCase):
    """rule_matches follows Claude Code's wildcard rule, which the ask-list tests rely on."""

    def test_a_star_matches_spaces_and_a_trailing_space_star_matches_the_bare_command(self):
        self.assertTrue(rule_matches("git push * main", "git push -u origin main"))
        self.assertTrue(rule_matches("git stash pop *", "git stash pop"))
        self.assertFalse(rule_matches("git stash pop *", "git stash popx"))
        self.assertFalse(rule_matches("git push * main", "git push origin +main"))


class ForcePushRoutineTests(GitCase):
    """asks_force_push: a force push of the checked-out issue branch to its own remote branch passes (criterion 1)."""

    def test_the_branchs_own_force_pushes_pass(self):
        self.check_routine(("git push --force", "git push --force-with-lease", "git push -f", "git push -fu origin issue-12-x",
                            "git push -u -f origin issue-12-x", "git push origin +issue-12-x"), self.fixture.task)
        self.check_routine(("git -C %s push --force" % self.fixture.task,), self.fixture.main)

    def test_a_refspec_on_the_command_line_ignores_push_default_and_remote_push(self):
        rows = ("git push -f origin issue-12-x", "git push origin +issue-12-x")
        for pair in (("push.default", "matching"), ("push.default", "nothing"),
                     ("remote.origin.push", "refs/heads/*:refs/heads/*"),
                     ("remote.origin.push", "refs/heads/issue-12-x:refs/heads/issue-12-x")):
            with self.subTest(config=pair), self.fixture.config(pair):
                self.check_routine(rows, self.fixture.task)

    def test_a_remote_word_ignores_push_remote_settings(self):
        for pair in (("remote.pushDefault", "other"), ("branch.issue-12-x.pushRemote", "other")):
            with self.subTest(config=pair), self.fixture.config(pair):
                self.check_routine(("git push -f origin issue-12-x",), self.fixture.task)

    def test_remote_push_naming_the_branch_lets_a_bare_force_push_pass(self):
        with self.fixture.config(("remote.origin.push", "refs/heads/issue-12-x:refs/heads/issue-12-x")):
            self.check_routine(("git push --force",), self.fixture.task)

    def test_a_second_configured_remote_whose_head_is_another_branch_passes(self):
        with self.fixture.ref(self.fixture.task, "remote", "add", "backup", self.fixture.backup,
                              undo=("remote", "remove", "backup")):
            self.check_routine(("git push -f backup issue-12-x", "git push backup +issue-12-x"), self.fixture.task)

    def test_follow_tags_with_nothing_missing_passes(self):
        fx = self.fixture
        rows = ("git push -f origin issue-12-x",)
        with fx.config(("push.followTags", "true")):
            self.check_routine(rows, fx.task)
            with fx.ref(fx.task, "tag", "light", undo=("tag", "-d", "light")):
                self.check_routine(rows, fx.task)
            with fx.ref(fx.task, "tag", "-a", "-m", "m", "v-same", undo=("tag", "-d", "v-same")):
                git(fx.task, "push", "-q", "origin", "v-same")
                with fx.ref(fx.origin, "tag", "-m", "m", "-a", "v-extra", "main", undo=("tag", "-d", "v-extra")):
                    self.check_routine(rows, fx.task)
                git(fx.origin, "tag", "-d", "v-same")
            with fx.ref(fx.task, "tag", "-a", "-m", "m", "v-diff", undo=("tag", "-d", "v-diff")):
                with fx.ref(fx.origin, "tag", "v-diff", "main", undo=("tag", "-d", "v-diff")):
                    self.check_routine(rows, fx.task)


class ForcePushAsksTests(GitCase):
    """asks_force_push: any other target, a configuration that widens the push, or an unreadable remote asks
    (criterion 2)."""

    def test_another_target_or_branch_asks(self):
        fx = self.fixture
        self.check_harmful(("git push -f origin main", "git push origin +main", "git push --force origin feature-x",
                            "git push -f origin issue-99-other", "git push -uf origin issue-12-x main",
                            "git push -f --all", "git push -f --tags", "git push -f origin issue-12-x:main",
                            "git push -f ../elsewhere issue-12-x"), fx.task)
        self.check_harmful(("git push --force",), fx.feature)
        self.check_harmful(("git push --force",), fx.detached)

    def test_no_upstream_asks(self):
        with self.fixture.unset("branch.issue-12-x.remote"):
            self.check_harmful(("git push --force",), self.fixture.task)

    def test_a_configuration_that_widens_a_bare_push_asks(self):
        for pair in (("branch.issue-12-x.pushRemote", "other"), ("remote.pushDefault", "other"),
                     ("push.default", "matching"), ("push.default", "nothing"),
                     ("remote.origin.push", "refs/heads/*:refs/heads/*"), ("remote.origin.mirror", "true")):
            with self.subTest(config=pair), self.fixture.config(pair):
                self.check_hook_asks(("git push --force",), self.fixture.task)

    @contextlib.contextmanager
    def global_config(self, key, value):
        """A setting in the global file the hook's git reads (HOME is the case's temp folder; GIT_* is removed)."""
        path = os.path.join(self.tmp, ".gitconfig")
        git(self.tmp, "config", "--file", path, key, value)
        try:
            yield
        finally:
            git(self.tmp, "config", "--file", path, "--unset", key)

    def test_a_local_value_that_overrides_a_global_one_is_the_effective_one(self):
        """Copilot 4687742003 and 4687742048: git uses the last value, so a local setting wins over a global one."""
        for key, global_value, local_value in (("remote.pushDefault", "origin", "other"), ("push.default", "simple", "matching"),
                                               ("branch.issue-12-x.pushRemote", "origin", "other")):
            with self.subTest(key=key), self.global_config(key, global_value), self.fixture.config((key, local_value)):
                self.check_hook_asks(("git push --force",), self.fixture.task)

    def test_a_local_value_that_overrides_a_global_one_can_let_the_push_pass(self):
        for key, global_value, local_value in (("remote.pushDefault", "other", "origin"), ("push.default", "matching", "simple"),
                                               ("branch.issue-12-x.pushRemote", "other", "origin")):
            with self.subTest(key=key), self.global_config(key, global_value), self.fixture.config((key, local_value)):
                self.check_routine(("git push --force",), self.fixture.task)

    def test_follow_tags_with_a_tag_the_remote_lacks_asks(self):
        fx = self.fixture
        with fx.config(("push.followTags", "true")), fx.ref(fx.task, "tag", "-a", "-m", "m", "v-new",
                                                            undo=("tag", "-d", "v-new")):
            self.check_hook_asks(("git push --force", "git push -f origin issue-12-x"), fx.task)

    def test_a_mirror_or_a_missing_url_asks_for_an_explicit_refspec(self):
        fx = self.fixture
        with fx.config(("remote.origin.mirror", "true")):
            self.check_hook_asks(("git push -f origin issue-12-x",), fx.task)
        with fx.config(("remote.origin.url", os.path.join(fx.root, "missing.git"))):
            self.check_hook_asks(("git push -f origin issue-12-x",), fx.task)

    def test_a_remote_pattern_mapping_the_branch_elsewhere_asks(self):
        rows = ("git push -f origin issue-12-x", "git push origin +issue-12-x")
        for value in ("refs/heads/issue-12-x:refs/heads/main", "refs/heads/*:refs/heads/release/*"):
            with self.subTest(value=value), self.fixture.config(("remote.origin.push", value)):
                self.check_hook_asks(rows + ("git push --force",), self.fixture.task)
                self.check_routine(("git push -f origin issue-12-x:issue-12-x",), self.fixture.task)

    def test_the_remotes_own_default_branch_asks(self):
        fx = self.fixture
        with fx.origin_head("issue-12-x"):
            self.check_hook_asks(("git push -f origin issue-12-x",), fx.task)
            git(fx.task, "remote", "set-head", "origin", "main")  # a stale local HEAD isn't read
            self.check_hook_asks(("git push -f origin issue-12-x",), fx.task)
        with fx.origin_head("nothing"):
            self.check_hook_asks(("git push -f origin issue-12-x",), fx.task)

    def test_a_second_push_destination_asks(self):
        fx = self.fixture
        rows = ((("remote.origin.pushurl", fx.other), False), (("remote.origin.url", fx.other), True),
                (("url.%s.pushInsteadOf" % fx.other, fx.origin), False), (("url.%s.insteadOf" % fx.other, fx.origin), False))
        for pair, add in rows:  # other.git's HEAD names issue-12-x while origin's names main
            with self.subTest(config=pair), fx.config(pair, add=add):
                self.check_hook_asks(("git push -f origin issue-12-x",), fx.task)


class AllowRewriteTests(GitCase):
    """asks_workspace_rewrite: a task worktree's own rewrites pass (criterion 7)."""

    ROWS = ("git reset --hard origin/main", "git checkout -- a.txt", "git restore --worktree a.txt", "git stash pop",
            "git branch -D issue-7-old", "git branch --delete --force issue-7-old", "git branch -d -f issue-7-old",
            "git branch -df issue-7-old", "git filter-branch -f --msg-filter 'cat' main..HEAD",
            "git filter-branch --msg-filter 'cat' -- main..issue-12-x", "git filter-branch --msg-filter cat origin/main..HEAD",
            "git filter-branch --msg-filter cat HEAD~2..HEAD")

    def test_each_rewrite_in_the_task_worktree_passes(self):
        self.check_routine(self.ROWS, self.fixture.task)

    def test_a_base_by_sha_or_annotated_tag_passes(self):
        fx = self.fixture
        sha = git(fx.main, "rev-parse", "main")
        self.check_routine(("git filter-branch --msg-filter cat %s..HEAD" % sha,), fx.task)
        with fx.ref(fx.main, "tag", "-a", "-m", "m", "v1.0", "main", undo=("tag", "-d", "v1.0")):
            self.check_routine(("git filter-branch --msg-filter 'cat' v1.0..HEAD",), fx.task)


class DenyRewriteTests(GitCase):
    """asks_workspace_rewrite: the same rewrites elsewhere, or beyond the branch's own commits, ask (criterion 8)."""

    def test_the_main_checkout_a_feature_worktree_and_a_detached_head_ask(self):
        for where in (self.fixture.main, self.fixture.feature, self.fixture.detached):
            with self.subTest(where=where):
                self.check_harmful(AllowRewriteTests.ROWS, where)

    def test_a_branch_delete_of_another_branch_asks(self):
        self.check_harmful(("git branch -D main", "git branch -D feature-x", "git branch -D issue-7-old feature-x",
                            "git branch -df feature-x", "git branch --delete --force", "git branch -D -r origin/x",
                            "git branch -D issue-7"), self.fixture.task)

    def test_a_filter_branch_beyond_the_branch_asks(self):
        self.check_harmful(("git filter-branch --msg-filter cat -- --all", "git filter-branch --msg-filter cat main..feature-x",
                            "git filter-branch --msg-filter cat main..HEAD feature-x",
                            "git filter-branch --msg-filter cat main~1..HEAD",
                            "git filter-branch --msg-filter cat issue-99-other..HEAD",
                            "git filter-branch --msg-filter cat nope..HEAD",
                            "git filter-branch --tag-name-filter cat main..HEAD",
                            "git filter-branch --state-branch s main..HEAD"), self.fixture.task)

    def test_a_range_whose_commits_another_ref_holds_asks(self):
        fx = self.fixture
        rows = ("git filter-branch --msg-filter cat main..HEAD",)
        with fx.ref(fx.main, "branch", "issue-13-y", "issue-12-x", undo=("branch", "-D", "issue-13-y")):
            self.check_hook_asks(rows, fx.task)
        with fx.ref(fx.main, "tag", "shared", "issue-12-x", undo=("tag", "-d", "shared")):
            self.check_hook_asks(rows, fx.task)

    def test_a_base_branch_at_the_same_commit_as_main_asks(self):
        fx = self.fixture
        with fx.ref(fx.main, "branch", "issue-98-same", "main", undo=("branch", "-D", "issue-98-same")):
            self.check_hook_asks(("git filter-branch --msg-filter cat issue-98-same..HEAD",), fx.task)


class RestApiTests(AskCase):
    """asks_rest_api: a gh api call to actions/, git/refs or protection asks unless it is a GET (criteria 3 and 4)."""

    def test_a_get_passes(self):
        self.check_routine(("gh api repos/owner/project/actions/jobs/123/logs",
                            "gh api repos/owner/project/git/refs/heads/issue-1-x",
                            "gh api repos/owner/project/branches/main/protection",
                            "gh api -X GET repos/o/r/actions/runs", "gh api --method=get repos/o/r/git/refs",
                            "gh api repos/o/r/actions/runs --jq '.workflow_runs[0].id'"))

    def test_another_method_or_a_field_asks(self):
        self.check_harmful(("gh api -X POST repos/o/r/actions/workflows/ci.yml/dispatches -f ref=main",
                            "gh api --method POST repos/o/r/actions/runs/1/rerun", "gh api -X POST repos/o/r/actions/runs/1/cancel",
                            "gh api repos/o/r/git/refs -f ref=refs/heads/x -f sha=abc",
                            "gh api -X PATCH repos/o/r/git/refs/heads/x -F sha=abc", "gh api -XPATCH repos/o/r/git/refs/heads/x",
                            "gh api repos/o/r/branches/main/protection --input p.json",
                            "gh api -X DELETE repos/o/r/branches/main/protection"))

    def test_a_call_with_no_path_is_refused(self):
        self.check_hook_refused(("gh api -X POST", "gh api"))  # #2314: a gh api call with no endpoint fails closed


class ExpansionTests(AskCase):
    """asks_api_expansion: a shell expansion the hook can't read in what the decision reads asks (criterion 10)."""

    def test_an_expansion_in_the_endpoint_method_or_a_field_asks(self):
        self.check_hook_asks(('gh api repos/o/r/actions/runs/1 -X "$M"', 'gh api repos/o/r/git/refs -f "sha=$S"'))
        # #2314: an expansion where gh reads options or the query, or an unquoted one, is refused before the ask cases.
        self.check_hook_refused(('gh api "$API_PATH" -X POST', "gh api $P", 'gh api "repos/o/r/$(echo actions)/runs/1/rerun" -X POST',
                                 'gh api graphql -f query="`cat payload.graphql`"', 'gh api graphql -f query="$(cat q.graphql)"',
                                 'gh api graphql -f query="$Q"'))

    def test_a_comment_hides_nothing_and_shows_nothing(self):
        """Copilot, review of db6167bba: an apostrophe in a comment isn't a quote, and a # inside a word isn't a comment."""
        self.check_hook_asks(("echo it's",))
        self.check_hook_refused(("# don't change shared state\ngh api \"`cat endpoint.txt`\" -X POST",
                                 'echo a#b && gh api "$P" -X POST', "echo x # it's\ngh api $P"))  # #2314
        self.check_routine(("# see `x`\ngh api repos/o/r/actions/runs/1", "echo '#' ; gh api repos/o/r/actions/runs/1"))

    def test_text_quoting_makes_literal_passes(self):
        self.check_routine(("gh api repos/o/r/actions/runs --jq '.runs[] | \"$\" + .name'",
                            "gh api graphql -f query='query { viewer { login } }'",
                            "gh api graphql -f query='query { viewer { login } } # `x` $y'"))


class GraphqlBodyTests(AskCase):
    """asks_graphql_body: a body the command text doesn't show asks (criterion 5, case E). The #2340 route reads a body
    file first and refuses one it can't check (stdin, a relative path) or that holds createPullRequest, and a refusal
    wins over an ask, so the ask is reached through an absolute, readable file holding a read query."""

    def test_a_body_from_a_file_or_stdin_is_refused(self):  # #2314: the query isn't readable from the command
        self.check_hook_refused(("gh api graphql --input payload.json", "gh api graphql --input -",
                              "gh api graphql -F query=@mutation.graphql", "gh api graphql -F query=@-",
                              "gh api graphql --field query=@q.graphql"))

    def test_an_absolute_or_enterprise_graphql_url_is_graphql_too(self):
        """Copilot, review of db6167bba: endpoint_path of https://api.github.com/graphql is /graphql."""
        self.check_hook_refused(("gh api https://api.github.com/graphql --input payload.json",
                              "gh api https://api.github.com/graphql --input -", "gh api /graphql -F query=@q.graphql",
                              "gh api https://host.example/api/graphql -F query=@-"))


class GraphqlCloseTests(AskCase):
    """asks_graphql_close, graphql_tokens, is_mutation, sets_state_closed and closing_field: a mutation that sets a
    state to CLOSED asks; reads and other text pass (criteria 5 and 6)."""

    @staticmethod
    def query(text):
        return "gh api graphql -f query='%s'" % text

    def test_a_read_naming_closed_passes(self):
        self.check_routine((self.query('query{repository(owner:"o",name:"r"){issues(states: CLOSED){totalCount}}}'),
                            self.query('query{repository(owner:"o",name:"r"){issues(states: CLOSED){nodes{... on BranchProtectionRule{pattern}}}}}'),
                            self.query('query { search(query: "mutation state: CLOSED") { issueCount } }')))

    def test_a_mutation_setting_closed_asks(self):
        self.check_harmful((self.query('mutation{updatePullRequest(input:{pullRequestId:"P",state:CLOSED}){clientMutationId}}'),))
        # #2314: updateIssue is refused, naming edit-issue.sh, before the ask cases
        self.check_hook_refused((self.query('mutation{updateIssue(input:{id:"I", state: CLOSED}){issue{id}}}'),
                                 self.query('mutation($s: IssueState){updateIssue(input:{id:"I", state: $s}){issue{id}}}'),
                                 "gh api graphql -f s=CLOSED -f query='mutation($s: IssueState){updateIssue(input:{id:\"I\", state: $s}){issue{id}}}'",
                                 "gh api graphql -F input[state]=CLOSED -f query='mutation($input: UpdateIssueInput!){updateIssue(input: $input){issue{id}}}'"))

    def test_lexing_follows_the_grammar(self):
        self.check_hook_refused((self.query('mutation{updateIssue(input:{id:"I", state: # note\nCLOSED}){issue{id}}}'),
                                 self.query('mutation{updateIssue(input:{id:"I",state:CLOSED}){issue{id}}}'),
                                 self.query('mutation{updateIssue(input:{id:"I", body:"unterminated}){issue{id}}}'),
                                 self.query('mutation{updateIssue(input:{id:"I", body:"state: CLOSED"}){issue{id}}}')))  # #2314

    def test_a_mutation_to_an_absolute_url_asks_and_a_read_passes(self):
        closing = 'mutation { updateIssue(input:{id:"I", state:CLOSED}) { issue { id } } }'
        self.check_hook_refused(("gh api https://api.github.com/graphql -f query='%s'" % closing,
                                 "gh api /graphql -f query='%s'" % closing,
                                 "gh api https://host.example/api/graphql -f query='%s'" % closing))  # #2314
        self.check_routine(("gh api https://api.github.com/graphql -f query='query { viewer { login } }'",))

    def test_single_quoted_variables_are_read_as_variables(self):
        """Copilot 4687742088: the $ that single quotes make literal still lexes as a variable."""
        status = ("mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) { updateProjectV2ItemFieldValue("
                  "input: {projectId: $project, itemId: $item, fieldId: $field, value: {singleSelectOptionId: $option}}) "
                  "{ projectV2Item { id } } }")
        self.check_hook_refused((self.query(status) + " -f project=P -f item=I -f field=F -f option=O",
                                 self.query("mutation($id: ID!, $s: IssueState!) { updateIssue(input:{id:$id, state:$s}) "
                                            "{ issue { id } } }") + " -f id=I -f s=CLOSED"))  # #2314

    def test_the_project_status_write_is_refused_naming_the_scripts(self):  # #2314: set-status.sh is the way
        self.check_hook_refused(("gh project item-edit --id X --project-id P --field-id F --single-select-option-id O",
                            self.query('mutation{updateProjectV2ItemFieldValue(input:{projectId:"P",itemId:"I",fieldId:"F",value:{singleSelectOptionId:"O"}}){projectV2Item{id}}}'),
                            self.query('mutation{updateProjectV2ItemFieldValue(input:{projectId:"P",itemId:"I",fieldId:"F",value:{text:"CLOSED"}}){projectV2Item{id}}}'),
                            self.query('mutation{updateProjectV2ItemFieldValue(input:{projectId:"P",itemId:"I",fieldId:"F",value:{text:"state: CLOSED"}}){projectV2Item{id}}}')))


class UnresolvedTests(GitCase):
    """What the ask cases can't resolve asks (criterion 10); the deadline and a core fault still refuse."""

    def test_text_that_cant_be_split_asks_unless_a_route_refuses_first(self):
        self.check_hook_asks(('git push -f origin "issue-12-x',), self.fixture.task)
        self.assert_refused(self.run_in(WRITE + "; echo 'unterminated", self.fixture.task))

    def test_a_working_folder_that_isnt_a_repository_or_is_missing_asks(self):
        self.check_hook_asks(("git push --force",), self.tmp)
        self.check_hook_asks(("git push --force",), None)
        self.check_hook_asks(("git push --force",), os.path.join(self.tmp, "missing"))

    def test_a_command_that_moves_or_prefixes_asks(self):
        self.check_hook_asks(("cd /x && git reset --hard", "cd .. && git push -f", "git -c push.default=matching push --force",
                              "git --git-dir=x push --force"), self.fixture.task)

    def test_a_variable_prefix_refuses_before_the_git_ask_case(self):
        for command in ("FOO=1 git push --force", "env GIT_DIR=x git push --force"):
            with self.subTest(row=command):
                self.assert_refused(self.run_in(command, self.fixture.task), err=ASSIGNMENT_MESSAGE)

    def test_a_listed_global_option_and_a_relative_c_path_are_read(self):
        self.check_routine(("git --no-pager push --force", "git -C . -C . push -f"), self.fixture.task)
        self.check_routine(("git -C task push --force",), self.fixture.root)

    def test_an_env_or_sudo_prefix_that_changes_where_git_runs_asks(self):
        """Copilot 4687895266: env -C and sudo -D run git in another folder, so the task-worktree cwd says nothing."""
        main = self.fixture.main
        self.check_hook_asks(("env -C %s git reset --hard HEAD" % main, "env --chdir %s git reset --hard HEAD" % main,
                              "sudo -D %s git reset --hard HEAD" % main, "sudo --chdir %s git reset --hard HEAD" % main,
                              "env git push --force", "sudo git push -f"), self.fixture.task)

    def test_an_earlier_command_that_may_change_the_repository_asks_but_a_read_or_commit_passes(self):
        """Copilot 4687895309: the hook reads the repository before any command of the text runs."""
        self.check_hook_asks(("git switch release && git reset --hard HEAD~1", "git checkout main; git push --force",
                              "git config push.default matching && git push --force", "./x.sh && git push -f",
                              "git fetch | cat; git push --force", "(git branch -m other); git push --force",
                              "git add -A && git switch x && git push --force"), self.fixture.task)
        self.check_routine(("git add -A && git commit -m x && git push --force",
                            "git commit --amend --no-edit && git push --force-with-lease",
                            "git status; git log -1; echo done; git reset --hard origin/main"), self.fixture.task)

    def test_a_substitution_before_or_in_the_git_command_asks_but_quoted_text_passes(self):
        """QA, round 2 at db6167bba: a substitution can run a state change the hook never sees."""
        self.check_hook_asks(('echo "$(git switch release)" && git reset --hard HEAD', "echo `git switch release` && git reset --hard HEAD",
                              'echo "`git switch release`" && git reset --hard HEAD', "echo `git switch release`; git push --force",
                              "git reset --hard `git switch release` ", 'git reset --hard "$(git rev-parse origin/main)"',
                              "git reset --hard <(git switch release)"), self.fixture.task)
        self.check_routine(("git reset --hard origin/main", "git commit -m '$(x)' && git push --force",
                            "git commit -m 'a `b`' && git push --force", "echo '<(x)' \\`y && git push --force"), self.fixture.task)

    def test_an_earlier_git_command_with_a_global_option_that_runs_code_asks(self):
        self.check_hook_asks(("git -c alias.status='!git switch release' status && git reset --hard HEAD~1",
                              "git --git-dir=x status && git push --force"), self.fixture.task)
        self.check_routine(("git --no-pager log && git push --force", "git -C . status && git push --force"), self.fixture.task)

    def test_past_the_deadline_the_git_case_refuses(self):
        data = json.dumps(dict(payload("Bash", {"command": "git push --force"}), cwd=self.fixture.task)).encode("utf-8")
        result = self.run_raw(data, env=dict(self.env, **{VARIABLE: "0"}), target=TARGET, timeout=TIMEOUT)
        self.assert_refused(result, err=PAST_DEADLINE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
