"""Tests for ../dispatch-status.py, the PreToolUse (Agent) hook core that refuses a developer dispatch unless the
brief's `Task: #NNN` line names a task whose project-2 Status is In Progress or Not Ready (#501). Each test runs the
core through ../launch.sh, as settings.json does, with CLAUDE_PROJECT_DIR set to a fresh temporary directory, never
the live repository. PATH holds only the folder of the gh a test names (by default ../../scripts/tests/fake-gh) and a
temporary folder without one, so no test can reach the real gh. Each TestCase class covers one function of
dispatch-status.py, named in its docstring. The temp folder, run_raw, run_tool and the payload builders are
run_message_times.py's (N1 a).

Usage: python3 -I -B run_dispatch_status.py
"""
import collections
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)
launch = os.path.join(hooks, "launch.sh")
root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(hooks))))  # <root>/.process/adapters/claude/hooks
fake_gh = os.path.join(root, ".claude", "scripts", "tests", "fake-gh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

TARGET = [launch, "dispatch-status", "block"]
TIMEOUT = 10
VARIABLE = "DISPATCH_STATUS_DEADLINE_SECONDS"
REPOSITORY = "DiscipledChurch/multipli"
DEVELOPERS = ("csharp-api-developer", "csharp-business-developer", "sql-developer", "typescript-developer")
BRIEF = "Task: #501\nDo it.\nChecked: no file claims"
NO_LINE = "Do it.\nChecked: no file claims"
NO_TASK = ("dispatch-status hook: a developer brief needs exactly one line that is only \"Task: #NNN\", the task's "
           "issue number; blocking\n")
NO_READ = "dispatch-status hook: can't read task #501's Status; blocking\n"
# The one item project_item finds, In Progress, as a gh that also exits non-zero would print it.
OPEN_ITEM = ('{"data": {"repository": {"issue": {"projectItems": {"nodes": [{"id": "PVTI_501", "project": {"number": '
             '2, "owner": {"login": "DiscipledChurch"}}, "fieldValueByName": {"name": "In Progress"}}]}}}}}')
MINIMAL = {"name": "x", "owners": {}, "labels": {}, "matrix": []}  # every required key, no optional one
TRACKER = {"kind": "github-project", "owner": "DiscipledChurch", "number": 2, "statusField": "Status",
           "openStatuses": ["In Progress", "Not Ready"]}
MULTIPLI = dict(MINIMAL, tracker=TRACKER, repository={"host": "github", "slug": REPOSITORY})
MISSING = run_message_times.MISSING
payload = run_message_times.payload
Result = collections.namedtuple("Result", "code out err seconds")


def developer(**fields):
    """A PreToolUse Agent tool_input for a developer with a good brief; a keyword replaces a field, and MISSING leaves
    it out."""
    return run_message_times.agent(**dict({"subagent_type": "typescript-developer", "prompt": BRIEF}, **fields))


def item(number, status):
    """One project-2 item of fake_gh.py's state."""
    return {"id": "PVTI_%d" % number, "content": {"number": number, "repository": REPOSITORY, "type": "Issue"},
            "status": status}


def scenario(status, **flags):
    """fake_gh.py's state with task 501 at status; a keyword is another state key."""
    return dict({"items": [item(501, status)]}, **flags)


def core():
    """../dispatch-status.py as a new module object; it runs nothing at import."""
    spec = importlib.util.spec_from_file_location("dispatch_status_under_test",
                                                  os.path.join(hooks, "dispatch-status.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookCase(run_message_times.HookCase):
    hook = launch
    prefix = "dispatch-status-tests-"
    Result = Result
    message = NO_TASK

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        for tool in ("bash", "dirname"):  # what launch.sh and the fake gh need, without /usr/bin's other tools
            os.symlink(shutil.which(tool, path="/usr/bin:/bin"), os.path.join(self.bin, tool))
        self.gh_state = os.path.join(self.tmp, "state.json")
        self.gh_log = os.path.join(self.tmp, "calls.jsonl")
        self.write_project(MULTIPLI)

    def write_project(self, values):
        """<project>/.process/project.json holding values, or no file when values is None; a string is written as is."""
        folder = os.path.join(self.project, ".process")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "project.json")
        if os.path.lexists(path):
            os.unlink(path)
        if values is not None:
            with open(path, "w", encoding="utf-8") as file:
                file.write(values if isinstance(values, str) else json.dumps(values))

    def script_gh(self, body):
        """A folder holding a two-line gh script that runs body; its path."""
        folder = os.path.join(self.tmp, "gh-script")
        os.mkdir(folder)
        path = os.path.join(folder, "gh")
        with open(path, "w") as file:
            file.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o755)
        return folder

    def given(self, state, gh=fake_gh, **environ):
        """The next runs see state in the fake gh, an empty gh log, and gh's folder first on PATH."""
        with open(self.gh_state, "w") as file:
            json.dump(state, file)
        with open(self.gh_log, "w"):
            pass
        self.env.update(environ, PATH=os.pathsep.join([gh, self.bin]), FAKE_GH_STATE=self.gh_state,
                        FAKE_GH_LOG=self.gh_log)

    def run_agent(self, tool_input=None):
        return self.run_tool("Agent", developer() if tool_input is None else tool_input, target=TARGET,
                             timeout=TIMEOUT)

    def gh_calls(self):
        """Each logged gh call's argv."""
        with open(self.gh_log) as file:
            return [json.loads(line) for line in file]

    def assert_one_query(self):
        self.assertEqual([call[:2] for call in self.gh_calls()], [["api", "graphql"]])


class RefusalTests(HookCase):
    """refusal: only In Progress and Not Ready pass, and any other Status is refused by name (criteria 1, 3 and 4)."""

    def test_an_open_status_passes(self):
        for status in ("In Progress", "Not Ready"):
            with self.subTest(status=status):
                self.given(scenario(status))
                self.assert_passed(self.run_agent(developer(run_in_background=True)))
                self.assert_one_query()

    def test_any_other_status_is_refused_by_name(self):
        start = "Run .claude/scripts/start-task.sh 501 first.\n"
        closed = ", not open for development.\n"
        rows = (("Todo", scenario("Todo"), "Task #501 is Todo. " + start),
                ("Planned", scenario("Planned"), "Task #501 is Planned. " + start),
                ("Status unset", scenario(None), "Task #501 has no Status. " + start),
                ("not on project 2", {"items": []}, "Task #501 has no Status. " + start),
                ("Complete", scenario("Complete"), "Task #501 is Complete" + closed),
                ("Ready", scenario("Ready"), "Task #501 is Ready" + closed),
                ("Needs Review", scenario("Needs Review"), "Task #501 is Needs Review" + closed),
                ("Done", scenario("Done"), "Task #501 is Done" + closed))
        for name, state, err in rows:
            with self.subTest(row=name):
                self.given(state)
                self.assert_refused(self.run_agent(), err=err)
                self.assert_one_query()
        with self.subTest(row="the named task, not the first on the board"):
            self.given({"items": [item(501, "In Progress"), item(502, "Todo")]})
            self.assert_refused(self.run_agent(developer(prompt="Task: #502\nDo it.")),
                                err="Task #502 is Todo. Run .claude/scripts/start-task.sh 502 first.\n")

    def test_todo_is_refused_for_every_developer_type(self):
        for kind in DEVELOPERS:
            with self.subTest(kind=kind):
                self.given(scenario("Todo"))
                self.assert_refused(self.run_agent(developer(subagent_type=kind)),
                                    err="Task #501 is Todo. Run .claude/scripts/start-task.sh 501 first.\n")


class GhTests(HookCase):
    """gh and the read around it: one attempt under a 5-second deadline, and any failure refuses (criterion 2)."""

    def test_a_failed_read_is_refused(self):
        rows = (("exit 1", scenario("In Progress", raw_error={"graphql": "HTTP 502"})),
                ("not JSON", scenario("In Progress", raw_output={"graphql": "nope"})),
                ("wrong shape, KeyError", scenario("In Progress", raw_output={"graphql": '{"data": {}}'})),
                ("wrong shape, TypeError", scenario("In Progress", raw_output={
                    "graphql": '{"data": {"repository": {"issue": null}}}'})))
        for name, state in rows:
            with self.subTest(row=name):
                self.given(state)
                self.assert_refused(self.run_agent(), err=NO_READ)
                self.assert_one_query()
        with self.subTest(row="gh missing"):
            empty = os.path.join(self.tmp, "no-gh")
            os.mkdir(empty)
            self.given(scenario("In Progress"), gh=empty)
            self.assert_refused(self.run_agent(), err=NO_READ)
        with self.subTest(row="exit 1 with an open item on stdout"):
            self.given({}, gh=self.script_gh("echo '%s'; exit 1" % OPEN_ITEM))
            self.assert_refused(self.run_agent(), err=NO_READ)

    def test_a_hanging_gh_is_refused_at_the_deadline(self):
        self.given({}, gh=self.script_gh("/bin/sleep 30"), **{VARIABLE: "0.3"})
        result = self.run_agent()
        self.assert_refused(result, err=NO_READ)
        self.assertLess(result.seconds, 3)

    def test_a_read_past_the_deadline_makes_one_attempt(self):
        module = core()
        expired = subprocess.TimeoutExpired("gh", 5)
        with unittest.mock.patch.object(module.subprocess, "run", side_effect=expired) as run:
            line = module.refusal(501, ("DiscipledChurch", "2", REPOSITORY, ["In Progress"], "Status"))
        self.assertEqual(line + "\n", NO_READ)
        self.assertEqual(run.call_count, 1)

    def test_gh_runs_under_the_5_second_deadline(self):
        module = core()
        environ ={name: value for name, value in os.environ.items() if name != VARIABLE}
        done = unittest.mock.Mock(stdout=b'{"found": 1}')
        with unittest.mock.patch.dict(os.environ, environ, clear=True):
            with unittest.mock.patch.object(module.subprocess, "run", return_value=done) as run:
                value = module.gh("api", "graphql")
        self.assertEqual(value, {"found": 1})
        self.assertEqual(run.call_args_list, [unittest.mock.call(["gh", "api", "graphql"], capture_output=True,
                                                                 check=True, timeout=5)])


class ReadInputTests(HookCase):
    """read_input: only a call with tool_name exactly Agent and a subagent_type ending in -developer is acted on; all
    else exits 0 silently with no gh call (criterion 5). Every row has a Todo task, which a developer call would have
    refused."""

    def assert_silent(self, data):
        self.assert_passed(self.run_raw(data, target=TARGET, timeout=TIMEOUT))
        self.assertEqual(self.gh_calls(), [])

    def test_stdin_that_is_not_a_developer_call_shape_exits_silently(self):
        no_input = payload("Agent", developer())
        del no_input["tool_input"]
        rows = [("not JSON", b"Task: #501"), ("empty", b""),
                ("tool_input missing", json.dumps(no_input).encode("utf-8"))]
        rows += [("root " + name, json.dumps(root).encode("utf-8"))
                 for name, root in (("array", [payload("Agent", developer())]), ("string", "x"), ("null", None),
                                    ("number", 0))]
        rows += [("tool_input " + name, json.dumps(payload("Agent", value)).encode("utf-8"))
                 for name, value in (("array", [BRIEF]), ("string", BRIEF), ("null", None), ("number", 0))]
        self.given(scenario("Todo"))
        for name, data in rows:
            with self.subTest(row=name):
                self.assert_silent(data)

    def test_another_tool_exits_silently(self):
        no_name = payload("Agent", developer())
        del no_name["tool_name"]
        rows = [("missing", no_name)]
        rows += [(repr(name), payload(name, developer())) for name in ("Read", "SendMessage", "AgentX", "agent", None)]
        self.given(scenario("Todo"))
        for name, request in rows:
            with self.subTest(row=name):
                self.assert_silent(json.dumps(request).encode("utf-8"))

    def test_a_type_that_is_not_a_developer_exits_silently(self):
        self.given(scenario("Todo"))
        for name, kind in (("qa-analyst", "qa-analyst"), ("missing", MISSING), ("empty", ""), ("null", None),
                           ("number", 0), ("array", ["typescript-developer"])):
            for prompt in (BRIEF, NO_LINE):
                with self.subTest(row=name, prompt=prompt):
                    request = payload("Agent", developer(subagent_type=kind, prompt=prompt))
                    self.assert_silent(json.dumps(request).encode("utf-8"))


class ProjectTests(HookCase):
    """The tracker and repository come from .process/project.json; a project without them is skipped (#1771)."""

    def test_a_project_json_without_the_optional_keys_skips_the_check_cleanly(self):
        rows = (("minimal", MINIMAL), ("no file", None), ("tracker only", dict(MINIMAL, tracker=TRACKER)),
                ("repository only", dict(MINIMAL, repository={"host": "github", "slug": REPOSITORY})),
                ("no tracker, slug a number", dict(MINIMAL, repository={"slug": 5})),
                ("no tracker, slug without a slash", dict(MINIMAL, repository={"slug": "widgets"})),
                ("no tracker, repository a list", dict(MINIMAL, repository=[])))
        for name, values in rows:
            with self.subTest(row=name):
                self.write_project(values)
                self.given(scenario("Todo"))
                self.assert_passed(self.run_agent(developer(prompt="no task line here")))
                self.assertEqual(self.gh_calls(), [])

    def test_the_tracker_owner_and_number_and_the_repository_slug_are_the_projects(self):
        node = {"id": "PVTI_7", "project": {"number": 7, "owner": {"login": "Acme"}},
                "fieldValueByName": {"name": "In Progress"}}
        body = ("echo \"$@\" > \"%s\"\n" % os.path.join(self.tmp, "argv.txt")
                + "echo '" + json.dumps({"data": {"repository": {"issue": {"projectItems": {"nodes": [node]}}}}}) + "'")
        self.write_project(dict(MINIMAL, tracker=dict(TRACKER, owner="Acme", number=7),
                                repository={"host": "github", "slug": "Acme/widgets"}))
        self.given(scenario("Todo"), gh=self.script_gh(body))
        self.assert_passed(self.run_agent())
        with open(os.path.join(self.tmp, "argv.txt"), encoding="utf-8") as file:
            argv = file.read()
        self.assertIn("owner=Acme", argv)
        self.assertIn("name=widgets", argv)

    def test_the_status_field_is_the_trackers_and_is_sent_as_a_variable(self):
        node = {"id": "PVTI_2", "project": {"number": 2, "owner": {"login": "DiscipledChurch"}},
                "fieldValueByName": {"name": "In Progress"}}
        body = ("echo \"$@\" > \"%s\"\n" % os.path.join(self.tmp, "argv.txt")
                + "echo '" + json.dumps({"data": {"repository": {"issue": {"projectItems": {"nodes": [node]}}}}}) + "'")
        self.write_project(dict(MINIMAL, tracker=dict(TRACKER, statusField="Stage"), repository={
            "host": "github", "slug": REPOSITORY}))
        self.given(scenario("Todo"), gh=self.script_gh(body))
        self.assert_passed(self.run_agent())
        with open(os.path.join(self.tmp, "argv.txt"), encoding="utf-8") as file:
            argv = file.read()
        self.assertIn("statusField=Stage", argv)
        self.assertNotIn('name: "Status"', argv)

    def test_a_tracker_without_a_status_field_is_refused(self):
        tracker = {key: value for key, value in TRACKER.items() if key != "statusField"}
        self.write_project(dict(MINIMAL, tracker=tracker, repository={"slug": REPOSITORY}))
        self.given(scenario("In Progress"))
        self.assert_refused(self.run_agent(), err="dispatch-status hook: can't read .process/project.json; blocking\n")
        self.assertEqual(self.gh_calls(), [])

    def test_a_project_json_that_cannot_be_read_is_refused(self):
        refusal = "dispatch-status hook: can't read .process/project.json; blocking\n"
        rows = (("not JSON", "{"), ("not an object", "[]"), ("tracker a list", {"tracker": [], "repository": {}}),
                ("number a string", dict(MINIMAL, tracker=dict(TRACKER, number="2"),
                                         repository={"slug": REPOSITORY})),
                ("owner empty", dict(MINIMAL, tracker=dict(TRACKER, owner=""), repository={"slug": REPOSITORY})),
                ("slug a number", dict(MINIMAL, tracker=TRACKER, repository={"slug": 5})),
                ("slug without a slash", dict(MINIMAL, tracker=TRACKER, repository={"slug": "widgets"})),
                ("number zero", dict(MINIMAL, tracker=dict(TRACKER, number=0), repository={"slug": REPOSITORY})),
                ("number true", dict(MINIMAL, tracker=dict(TRACKER, number=True), repository={"slug": REPOSITORY})),
                ("owner missing", dict(MINIMAL, tracker={"number": 2}, repository={"slug": REPOSITORY})),
                ("over 1 MiB", json.dumps(MULTIPLI) + " " * (1024 * 1024)),
                ("NUL byte", "{\"a\": \"\x00\"}"), ("empty file", ""))
        for name, values in rows:
            with self.subTest(row=name):
                self.write_project(values)
                self.given(scenario("In Progress"))
                self.assert_refused(self.run_agent(), err=refusal)
                self.assertEqual(self.gh_calls(), [])

    def test_a_project_json_that_is_a_folder_or_a_link_is_refused(self):
        refusal = "dispatch-status hook: can't read .process/project.json; blocking\n"
        for kind in ("folder", "link"):
            with self.subTest(row=kind):
                self.write_project(None)
                path = os.path.join(self.project, ".process", "project.json")
                if kind == "folder":
                    os.mkdir(path)
                else:
                    real = os.path.join(self.tmp, "real.json")
                    with open(real, "w", encoding="utf-8") as file:
                        file.write(json.dumps(MULTIPLI))
                    os.symlink(real, path)
                self.given(scenario("In Progress"))
                self.assert_refused(self.run_agent(), err=refusal)
                self.assertEqual(self.gh_calls(), [])
                (os.rmdir if kind == "folder" else os.unlink)(path)


class MainTests(HookCase):
    """main: a developer brief without one `Task: #NNN` line is refused before any gh call (criterion 1)."""

    def test_a_brief_without_one_task_line_is_refused(self):
        self.given(scenario("In Progress"))
        for name, prompt in (("no line", NO_LINE), ("bold", "**Task:** #501"), ("trailing text", "Task: #501 (T23)"),
                             ("two lines", "Task: #501\nTask: #502")):
            with self.subTest(row=name):
                self.assert_refused(self.run_agent(developer(prompt=prompt)))
                self.assertEqual(self.gh_calls(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
