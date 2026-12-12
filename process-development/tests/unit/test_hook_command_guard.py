"""The command-guard hook core: its route table (event log, PR creation, issue commands), assignment refusals and the
gh api ask cases, run in-process through its stdin/stdout/exit contract."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/command-guard.py"
SCRIPTS = {"state": "tools/state.sh", "openPr": "tools/open-pr.sh", "newIssue": "tools/new.sh",
           "editIssue": "tools/edit.sh", "setStatus": "tools/status.sh"}
ASSIGNMENT = "Blocked by the command guard: a command may not set a variable"


def run_guard(event, project, env=None):
    """Run the hook core in-process on the event (an object or raw bytes): (exit code, stdout, stderr)."""
    raw = event if isinstance(event, bytes) else json.dumps(event).encode()
    stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with patch.object(sys, "stdin", stdin), patch.object(sys, "dont_write_bytecode", True), \
            patch.dict(os.environ, dict(CLAUDE_PROJECT_DIR=str(project), **(env or {}))), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            runpy.run_path(str(CORE), run_name="__main__")
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve() / "project"
        self.write_project({"scripts": SCRIPTS})

    def write_project(self, config):
        path = self.project / ".process/project.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config))

    def guard(self, command, cwd=None, env=None):
        event = {"tool_name": "Bash", "tool_input": {"command": command}}
        if cwd is not None:
            event["cwd"] = str(cwd)
        return run_guard(event, self.project, env)

    def assertRefused(self, command, message):
        code, out, err = self.guard(command)
        self.assertEqual((code, out), (2, ""), command)
        self.assertIn(message, err, command)
        return err

    def assertPasses(self, command):
        self.assertEqual(self.guard(command), (0, "", ""), command)

    def assertAsks(self, command, reason, cwd=None):
        code, out, err = self.guard(command, cwd)
        self.assertEqual((code, err), (0, ""), command)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual((decision["hookEventName"], decision["permissionDecision"]), ("PreToolUse", "ask"))
        self.assertIn(reason, decision["permissionDecisionReason"], command)


class RouteTests(GuardCase):
    def test_event_log_writes_name_the_state_script_and_other_targets_pass(self):
        log = ".plans/state-events.log"
        advice = "Log events with tools/state.sh log"
        refused = (f"echo x >> {log}", f"echo x > {log}", f"echo x 2>> {log}", f"echo x | tee {log}",
                   f"echo x | tee -a {log}", f"L={log}; echo x >> $L", f"export L={log}; echo >${{L}}",
                   f"declare L={log}; echo x > $L", f"command export L={log}; echo x > $L", f"time -p L={log} true; echo > $L")
        for command in refused:
            with self.subTest(command):
                self.assertRefused(command, advice)
        for command in ("echo x > other.log", f"cat {log}", f"echo {log}", "echo x >> $L",
                        f"echo x | tee other.log"):
            with self.subTest(command):
                code, out, err = self.guard(command)
                self.assertEqual((code, out), (0, ""))

    def test_pull_request_creation_routes_to_the_configured_script(self):
        advice = "Open PRs with tools/open-pr.sh"
        self.assertRefused("gh api graphql -f query='mutation{createPullRequest(input:{}){clientMutationId}}'", advice)
        body, nested = Path(self.temp.name) / "body.json", Path(self.temp.name) / "q.graphql"
        body.write_text(json.dumps({"variables": [{"q": "mutation{create\u0050ullRequest}"}]}))
        nested.write_text("mutation { createPullRequest }")
        quiet = Path(self.temp.name) / "quiet.json"
        quiet.write_text(json.dumps({"query": "query{viewer{login}}", "n": 3, "l": [1, ["x"]]}))
        refused = ("gh pr create", "gh pr create -R a/b -t x", "gh --repo a/b pr create", "gh api repos/o/r/pulls -X POST",
                   "gh api /repos/o/r/pulls/ -f title=x", "gh api repos/o/r/pulls?x=1 --method post",
                   "gh api https://api.github.com/repos/o/r/pulls --raw-field a=b", "gh api repos/o/r/pulls -XPOST",
                   "gh api graphql -F query=@/nonexistent/q", "gh api graphql --input /nonexistent/q",
                   "gh api graphql --input -", "gh api graphql --input relative.json", f"gh api graphql --input {body}",
                   f"gh api graphql -F query=@{nested}", f"gh api graphql --field query=@{Path(self.temp.name)}",
                   "gh api graphql -F query=@-", "gh api /api/graphql -f query='mutation{createPullRequest}'")
        for command in refused:
            with self.subTest(command):
                self.assertRefused(command, advice)
        self.assertRefused(f"gh api graphql --input {Path(self.temp.name)}/missing.json", advice)
        self.assertRefused(f"gh api graphql --input {quiet}", "it comes from --input")  # readable, holds no PR mutation
        passes = ("gh pr create --help", "gh pr create -h", "gh api repos/o/r/pulls", "gh api repos/o/r/pulls/3/reviews -X POST",
                  "gh api repos/o/r/pulls -X GET", "gh stack submit", "gh pr list", "gh api graphql -f query='query{viewer{login}}'",
                  "gh api graphql -f other=createPullRequest -f query='query{viewer{login}}'", "gh api --help repos/o/r/pulls -X POST",
                  "gh api repos/o/r/issues", "echo gh pr create", "git pr create")
        for command in passes:
            with self.subTest(command):
                code, out, err = self.guard(command)
                self.assertEqual((code, err), (0, ""), command)

    def test_issue_commands_name_the_issue_scripts_and_undecidable_ones_fail_closed(self):
        new, edit = "Create issues with tools/new.sh", "Edit issues with tools/edit.sh"
        status = "Set a Status with tools/status.sh."
        mutation = "gh api graphql -f query='mutation{%s(input:{}){x}}'"
        refused = {
            "gh issue create": new, "gh issue create -t a -b b": new, "gh -R a/b issue create": new,
            "gh api -X POST repos/o/r/issues": new, "gh api repos/o/r/issues -f title=x": new, mutation % "createIssue": new,
            "gh issue edit 3": edit, "gh issue close 3": edit, "gh issue reopen 3": edit,
            "gh api -X PATCH repos/o/r/issues/5": edit, "gh api repos/o/r/issues/5/labels -X DELETE": edit,
            "gh api repos/o/r/issues/5/sub_issues/9 -X POST": edit, "gh api /repos/o/r/issues/5/dependencies/x -X PUT": edit,
            "gh project item-edit": edit, mutation % "updateIssue": edit,
            mutation % "addBlockedBy": edit, mutation % "updateProjectV2ItemFieldValue": status,
            "gh api graphql -f query='mutation M($a:Int){a:closeIssue(input:{}){x} ...F} fragment F on Mutation{addSubIssue}'": edit,
            "gh api graphql -f query='mutation{...on Mutation{removeSubIssue}}'": edit,
            "gh api graphql -f query='query{x} mutation{# c\n reopenIssue(input:{s:\"}\"}){x}}'": edit,
            "gh api graphql -f query='mutation{x @include(if:true) {y} z:addLabelsToLabelable}'": edit,
            "echo `gh issue create`": new, "echo \"$(gh issue edit 3)\"": edit, "true; gh issue close 1": edit,
            "gh api graphql -f query=\"mutation{createIssue}\"": new,
            "gh api graphql -F query='mutation{closeIssue}'": edit, "gh api graphql -F n=3 --field query='mutation{closeIssue}'": edit,
            "gh api graphql -f query='mutation{ok(a:-1.5e3 b:[1]) c(d:\"\"\"x\\\"\"\"y\"\"\") closeIssue}'": edit,
        }
        for command, message in refused.items():
            with self.subTest(command):
                self.assertRefused(command, message)
        self.assertIn(status, self.assertRefused("gh project item-edit --id 1", edit))
        self.assertNotIn(status, self.assertRefused("gh issue edit 3", edit))
        undecided = {
            "gh issue edit $X": "an unquoted shell expansion", "gh api": "gh api has no endpoint",
            "gh api --bogus x": "unknown gh api option --bogus", "gh api -z x": "unknown gh api option -z",
            "gh api -X": "gh option -X has no value", "gh api graphql": "gh api graphql has no query",
            "gh issue edit \"$X\"": "a shell expansion where gh reads options", "gh issue edit --title": "gh option --title has no value",
            "gh api \"$E\" -X POST": "a shell expansion where gh reads options",
            "gh api repos/o/r/issues -X \"$M\"": "a shell expansion where gh reads options",
            "gh api graphql -f query=\"$Q\"": "pass it in single quotes",
            "gh api graphql -f query=$Q": "pass it in single quotes", "gh api graphql -f \"$N=x\"": "a field name holds a shell expansion",
            "gh api graphql -f query='mutation {'": "unclosed {",
            "gh api graphql -f query='{ a '": "unclosed {", "gh api graphql -f query='mutation { a(x: \"b) }'": "unterminated string",
            "gh api graphql -f query='mutation { a(x: \"\"\"b) }'": "unterminated block string",
            "gh api graphql -f query='mutation { a(x: 1 }'": "mismatched }", "gh api graphql -f query='mutation { a ? }'": "unexpected character",
            "gh api graphql -f query=''": "it is empty", "gh api graphql -f query='mutation'": "mutation has no selection set",
            "gh api graphql -f query='fragment F on'": "a fragment definition is malformed",
            "gh api graphql -f query='fragment F on T'": "fragment F has no selection set",
            "gh api graphql -f query='mutation{...F}'": "unknown fragment F", "gh api graphql -f query='mutation{...on T}'": "has no selection set",
            "gh api graphql -f query='mutation{a:}'": "an alias has no field", "gh api graphql -f query='mutation{)}'": "unexpected ) in a selection set",
            "gh api graphql -f query='query{x} 5'": "where a definition must start",
            "gh issue edit 3 -R": "gh option -R has no value", "gh -R": "gh option -R has no value",
                        "gh \"$S\" create": "gh's command words hold a shell expansion", "gh issue \"$S\"": "gh's command words hold a shell expansion",
            "gh api graphql -f 'unterminated": "can't parse a command that names gh", "gh issue -R \"$X\" create": "a shell expansion",
        }
        for command, message in undecided.items():
            with self.subTest(command):
                self.assertRefused(command, "command-guard hook: ")
                self.assertRefused(command, message)
        passes = ("gh issue list", "gh issue view 3 --web", "gh issue --help", "gh issue edit --help", "gh -h", "gh api --help -X POST x",
                  "gh api repos/o/r/issues -X GET", "gh api repos/o/r/issues/5", "gh api repos/o/r/issues/5/comments -X POST",
                  "gh project list", "gh issue", "gh project", "gh api graphql -f query='query{viewer{login}}'",
                  "gh api graphql -f query='mutation{addComment}'", "echo gh issue create", "gh -- issue create", "gh",
                  "gh version")
        for command in passes:
            with self.subTest(command):
                code, out, err = self.guard(command)
                self.assertEqual((code, out), (0, ""), command)


class AssignmentAndFaultTests(GuardCase):
    def test_a_command_that_sets_a_variable_is_refused_and_routes_add_their_advice(self):
        refused = ("A=1 cmd", "env A=1 cmd", "sudo A=1 cmd", "export A=1", "declare -x A=1", "env -i A=1 cmd", "time A=1 cmd",
                   "true && A=1 cmd", "echo \"$(date)\"; A=1 cmd", "readonly A=1", "local A=1", "typeset A=1", "/usr/bin/env A=1 cmd",
                   "sudo -u root env A=1 cmd", "echo hi\nA=1 cmd")
        for command in refused:
            with self.subTest(command):
                self.assertRefused(command, ASSIGNMENT)
        passes = ("echo $(date) A=1", "env -C A=1 cmd", "echo A=1", "cmd A=1", "env cmd A=1", "echo `date` A=1", "sudo -u A=1 cmd",
                  "env -i cmd", "FOO", "echo 'A=1 cmd'", "# A=1 cmd", "if true; then echo; fi", "(echo x)", "echo a$(date)b")
        for command in passes:
            with self.subTest(command):
                code, out, err = self.guard(command)
                self.assertEqual((code, err), (0, ""), command)
        combined = self.assertRefused("A=1 gh pr create", "Open PRs with tools/open-pr.sh")
        self.assertTrue(combined.rstrip().endswith("Do not retry with a variable prefix."))
        self.assertIn(ASSIGNMENT, combined)
        self.assertIn(ASSIGNMENT, self.assertRefused("echo x >> .plans/state-events.log; A=1 cmd", "Log events with"))
        # text after the route that can't be split or runs out of time still leaves the route's refusal standing
        self.assertRefused("echo x >> .plans/state-events.log; echo 'open", "Log events with")
        self.assertRefused("echo x >> .plans/state-events.log", "Log events with")

    def test_faults_and_unusable_input_follow_the_hook_contract(self):
        silent = (b"not json", b"[]", b"\xff\xfe", json.dumps({"tool_name": "Edit", "tool_input": {"command": "gh pr create"}}).encode(),
                  json.dumps({"tool_name": "Bash", "tool_input": {"command": 5}}).encode(),
                  json.dumps({"tool_name": "Bash", "tool_input": []}).encode(), json.dumps({"tool_name": "Bash"}).encode())
        for raw in silent:
            with self.subTest(raw):
                self.assertEqual(run_guard(raw, self.project), (0, "", ""))
        # a non-string cwd reads as none, so a force push asks instead of crashing
        code, out, err = run_guard({"tool_name": "Bash", "cwd": 5, "tool_input": {"command": "git push --force"}}, self.project)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("the input names no working folder", out)
        for bad in ({"scripts": {"state": 5}}, {"scripts": {"openPr": []}}, {"scripts": {"newIssue": 1}}):
            with self.subTest(bad):
                self.write_project(bad)
                self.assertRefused("echo ok", "command-guard hook: invalid scripts.")
        for env, message in (({"COMMAND_GUARD_DEADLINE_SECONDS": "0"}, "check past its deadline; blocking"),
                             ({"COMMAND_GUARD_DEADLINE_SECONDS": "nan"}, None), ({"COMMAND_GUARD_DEADLINE_SECONDS": "99"}, None)):
            with self.subTest(env):
                self.write_project({"scripts": SCRIPTS})
                code, out, err = run_guard({"tool_name": "Bash", "tool_input": {"command": "echo " + "x; echo y" * 200}}, self.project, env)
                if message:
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(message, err)
                else:
                    self.assertEqual((code, out, err), (0, "", ""))
        (self.project / ".process/project.json").write_text("{bad")
        self.assertRefused("echo ok", "can't read")


class GhAskTests(GuardCase):
    def test_gh_api_requests_the_hook_cannot_read_or_that_change_protected_state_ask(self):
        asks = {
            "gh api repos/o/r/actions/runs/1/cancel -X POST": "changes actions, refs or protection",
            "gh api repos/o/r/git/refs/heads/x -X DELETE": "a DELETE to repos/o/r/git/refs/heads/x",
            "gh api repos/o/r/branches/main/protection --method PUT": "changes actions, refs or protection",
            "gh api repos/o/r/actions/secrets -f a=b": "a POST to",
            "gh api \"repos/o/r/contents/$F\" -X GET": "a shell expansion in the endpoint, method or a field",
            "gh api repos/o/r/contents -F \"name=$V\"": "a shell expansion in the endpoint, method or a field",
            "gh api repos/o/r/contents -X \"$M\"": "a shell expansion in the endpoint, method or a field",
            "gh api graphql -f query='query{x}' -F body=@/etc/hosts": "the request body comes from a file or stdin",
            "gh api /graphql -f query='query{x}' -F body=@/etc/hosts": "the request body comes from a file or stdin",
            "gh api graphql -f query='mutation{updateThing(input:{state:CLOSED}){x}}'": "sets a state to CLOSED",
            "gh api graphql -f query='mutation($s:X){updateThing(input:{state: $s}){x}}'": "sets a state to CLOSED",
            "gh api graphql -f query='mutation{x}' -f state=closed": "sets a state to CLOSED",
            "gh api graphql -f query='mutation{x}' -F 'input[state]=CLOSED'": "sets a state to CLOSED",
            "gh api https://example.com/graphql -f query='mutation{x(state:CLOSED)}'": "sets a state to CLOSED",
            "echo 'open": "the command can't be split into words", "echo \"$(date\"": "the command can't be split into words", "echo \"$(date\"": "the command can't be split into words",
        }
        for command, reason in asks.items():
            with self.subTest(command):
                self.assertAsks(command, reason)
        passes = (
            "gh api repos/o/r/actions/runs", "gh api repos/o/r/actions/runs/1/cancel -X GET", "gh api repos/o/r/issues/1",
            "gh api graphql -f query='query{viewer{login}}'", "gh api graphql -f query='query{x(state:CLOSED)}'",
            "gh api graphql -f query='mutation{x(state:OPEN)}' -f state=open", "gh api graphql -f query='mutation M{x(a:{b:[{state:OPEN}]})}'",
            "gh api graphql -f query='mutation{x}' -f other=CLOSED", "gh api --help x",
            "gh api graphql -f query='mutation{x(a:\"\"\"state: CLOSED\"\"\") #state:CLOSED\n y}'", "gh pr view",
            "gh api repos/o/r/actions/runs -X POST --help", "echo hi && ls", "git status",
        )
        for command in passes:
            with self.subTest(command):
                code, out, err = self.guard(command)
                self.assertEqual((code, out, err), (0, "", ""), command)


if __name__ == "__main__":
    unittest.main()
