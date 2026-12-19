"""The per-iteration limits of open Requirements and open Tasks: where each comes from, how placement uses them and
which paths file work through them."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import datetime
import hashlib
import inspect
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import debt_filing, feature_filing, iteration_limits as limits, question_hold, planning_filing, requirement_split
from kit.runtime.broker_cli import BrokerRuntime
from kit.runtime.dispatch import Refused

from test_new_issue_options import load_new_issue
from test_worker_grants import GrantFixture

DAY = datetime.date(2026, 12, 9)
RUNTIME = Path(limits.__file__).resolve().parent
SLUG = "example/project"


def broker_file(home, **tracker):
    folder = Path(home) / ".process/brokers"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (hashlib.sha256(SLUG.encode()).hexdigest() + ".json")).write_text(json.dumps(dict(project=SLUG, tracker=tracker)))


class LimitSourceTests(unittest.TestCase):
    def test_a_limit_is_an_integer_of_at_least_one_and_a_wrong_one_names_its_key(self):
        self.assertEqual(limits.owner_limits(dict(iterationRequirementCap=4, iterationTaskCap=9.0, other=1), "here"),
                         dict(iterationRequirementCap=4, iterationTaskCap=9))
        self.assertEqual(limits.owner_limits(None, "here"), {})
        for bad in (0, "3", True, 2.5, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(limits.LimitError, "tracker.iterationTaskCap is .* in here"):
                limits.owner_limits(dict(iterationTaskCap=bad), "here")

    def test_the_broker_configuration_travels_to_children_as_one_environment_value(self):
        cfg = dict(tracker=dict(iterationRequirementCap=40, iterationTaskCap=200), project=SLUG)
        value = limits.environment_value(cfg)
        self.assertEqual(json.loads(value), dict(iterationRequirementCap=40, iterationTaskCap=200))
        self.assertEqual(limits.from_environment({limits.ENVIRONMENT: value}), dict(iterationRequirementCap=40, iterationTaskCap=200))
        self.assertIsNone(limits.environment_value(dict(project=SLUG)))
        self.assertEqual(limits.from_environment({}), {})
        for bad in ("nope", "[1]", '{"iterationTaskCap": 0}'):
            with self.subTest(bad=bad), self.assertRaises(limits.LimitError):
                limits.from_environment({limits.ENVIRONMENT: bad})

    def test_the_owner_machine_says_its_environment_first_then_the_broker_file_for_the_project(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(limits.machine_limits(SLUG, {}, home), {})
            broker_file(home, iterationRequirementCap=35, iterationTaskCap=150)
            self.assertEqual(limits.from_file(SLUG, home), dict(iterationRequirementCap=35, iterationTaskCap=150))
            self.assertEqual(limits.from_file("another/project", home), {})
            self.assertEqual(limits.machine_limits(SLUG, {}, home), dict(iterationRequirementCap=35, iterationTaskCap=150))
            self.assertEqual(limits.machine_limits(SLUG, {limits.ENVIRONMENT: '{"iterationRequirementCap":5}'}, home),
                             dict(iterationRequirementCap=5))
            broker_file(home, iterationTaskCap=0)
            with self.assertRaisesRegex(limits.LimitError, "broker configuration .*tracker.iterationTaskCap is 0"):
                limits.from_file(SLUG, home)

    def test_the_project_wins_over_the_machine_which_wins_over_the_kit_default(self):
        kit = dict(iterationRequirementCap=15, iterationTaskCap=150)
        self.assertEqual(limits.resolve({}, {}, kit), kit)
        self.assertEqual(limits.resolve({}, dict(iterationRequirementCap=35), kit), dict(iterationRequirementCap=35, iterationTaskCap=150))
        self.assertEqual(limits.resolve(dict(iterationRequirementCap=2), dict(iterationRequirementCap=35, iterationTaskCap=7), kit),
                         dict(iterationRequirementCap=2, iterationTaskCap=7))
        self.assertEqual(limits.kit_defaults(), kit)

    def test_a_registered_project_reads_its_own_file_then_the_machine_then_the_kit(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            (Path(root) / ".process").mkdir()
            binding = dict(slug=SLUG, root=root, project=dict(tracker=dict(iterationTaskCap=150, iterationRequirementCap=15)))
            project = lambda **tracker: (Path(root) / ".process/project.json").write_text(json.dumps(dict(tracker=tracker)))
            project()
            self.assertEqual(limits.for_project(binding, {}, home), dict(iterationRequirementCap=15, iterationTaskCap=150))
            broker_file(home, iterationRequirementCap=35, iterationTaskCap=120)
            self.assertEqual(limits.for_project(binding, {}, home), dict(iterationRequirementCap=35, iterationTaskCap=120))
            project(iterationTaskCap=90)
            self.assertEqual(limits.for_project(binding, {}, home), dict(iterationRequirementCap=35, iterationTaskCap=90))


class PlacementLimitTests(unittest.TestCase):
    """new_issue.py reads the limits itself, whoever runs it: the broker, a job, a worker or a person at a terminal."""

    def setUp(self):
        self.n = load_new_issue(self)
        self.schema = Path(self.n["KIT"]) / "policy/project.schema.json"
        self.project = os.environ["PROCESS_PROJECT_ROOT"] + "/.process/project.json"
        self.ordered = [dict(title="MVP%d" % k, startDate=(datetime.date(2026, 12, 7) + datetime.timedelta(days=14 * (k - 1))).isoformat(),
                             duration=14) for k in range(1, 8)]
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)

    def write(self, **tracker):
        data = json.loads(Path(self.project).read_text())
        data["tracker"] = dict(tracker)
        Path(self.project).write_text(json.dumps(data))

    def caps(self, environ=None):
        return self.n["iteration_caps"](self.project, str(self.schema), {} if environ is None else environ, self.home.name)

    def test_the_kit_default_applies_when_neither_the_project_nor_the_machine_names_a_limit(self):
        self.write()
        self.assertEqual(self.caps(), self.n["Caps"](15, 150))

    def test_the_machine_overrides_the_kit_and_the_project_overrides_the_machine(self):
        self.write()
        broker_file(self.home.name, iterationRequirementCap=35, iterationTaskCap=100)
        self.assertEqual(self.caps(), self.n["Caps"](35, 100))
        self.assertEqual(self.caps({limits.ENVIRONMENT: '{"iterationRequirementCap":20}'}), self.n["Caps"](20, 150))
        self.write(iterationRequirementCap=3)
        self.assertEqual(self.caps(), self.n["Caps"](3, 100))
        self.write(iterationRequirementCap=3, iterationTaskCap=8)
        self.assertEqual(self.caps({limits.ENVIRONMENT: '{"iterationRequirementCap":20,"iterationTaskCap":99}'}), self.n["Caps"](3, 8))

    def test_a_wrong_limit_anywhere_refuses_before_anything_is_created(self):
        self.write(iterationRequirementCap=0)
        with self.assertRaisesRegex(self.n["Refusal"], "tracker.iterationRequirementCap is 0 .*minimum rule of 1"):
            self.caps()
        self.write()
        broker_file(self.home.name, iterationTaskCap=0)
        with self.assertRaisesRegex(self.n["Refusal"], "broker configuration .*iterationTaskCap is 0"):
            self.caps()

    def test_a_worker_with_only_the_environment_places_by_the_owners_limit(self):
        self.write()
        place = lambda caps, held: self.n["iteration_for"]("Requirement", ["debt"], self.n["Parent"](5, "Feature", "MVP1"),
                                                           self.ordered, DAY, lambda: held, caps, 1)[0]
        held = {"MVP4": self.n["Held"](15, 10), "MVP5": self.n["Held"](20, 10)}
        self.assertEqual(place(self.caps(), held), "MVP6")
        worker = self.caps({limits.ENVIRONMENT: limits.environment_value(dict(tracker=dict(iterationRequirementCap=35)))})
        self.assertEqual(worker.requirements, 35)
        self.assertEqual(place(worker, held), "MVP4")
        self.assertEqual(place(self.n["Caps"](15, 150), dict(held, MVP4=self.n["Held"](3, 150))), "MVP6")

    def test_a_broker_hands_its_limits_to_everything_it_starts(self):
        cfg = dict(tracker=dict(iterationRequirementCap=35, iterationTaskCap=150))
        with patch.dict(os.environ, clear=False):
            BrokerRuntime.hand_down_iteration_limits(cfg)
            self.assertEqual(limits.from_environment(), dict(iterationRequirementCap=35, iterationTaskCap=150))
            BrokerRuntime.hand_down_iteration_limits(dict(project=SLUG))
            self.assertNotIn(limits.ENVIRONMENT, os.environ)


class WorkerLimitTests(GrantFixture):
    def test_the_worker_container_is_told_the_owners_limits_only_when_the_configuration_names_some(self):
        _, command = self.grant("development", base="b" * 40, lane="Standard")
        self.assertFalse([word for word in command if limits.ENVIRONMENT in word])
        cfg = dict(self.cfg, tracker=dict(iterationRequirementCap=35))
        _, command = self.grant("development", cfg=cfg, base="b" * 40, lane="Standard")
        self.assertIn("--env=%s=%s" % (limits.ENVIRONMENT, limits.environment_value(cfg)), command)


class FilingPathTests(unittest.TestCase):
    """Every path that files a Requirement or a Bug ends in the registered new-issue writer, which places by the limits."""

    def test_only_the_writer_and_the_task_filer_create_issues(self):
        creators = sorted(path.name for path in RUNTIME.glob("*.py")
                          if "createIssue" in path.read_text() or '"issue","create"' in path.read_text())
        self.assertEqual(creators, ["task_create.py"])

    def test_each_filing_route_writes_through_the_registered_writer(self):
        for module in (debt_filing, feature_filing, requirement_split, question_hold, planning_filing):
            with self.subTest(module=module.__name__):
                self.assertIn("file_native", inspect.getsource(module))
        self.assertIn('registered_program(binding, "newIssue")', inspect.getsource(debt_filing.file_native))
        self.assertIn('registered_program(source, "newIssue")', inspect.getsource(feature_filing.native_placement))
        self.assertIn('self.config["newIssue"]', (RUNTIME.parent / "scripts/baseline-bugs.py").read_text())

    def test_the_writer_places_every_requirement_and_bug_by_the_two_limits_and_every_other_kind_by_its_parent(self):
        source = (RUNTIME.parent / "scripts/new_issue.py").read_text()
        for rule in ("return at_offset(\"Bug\"", "at_offset(\"Requirement labeled stream:security\"", "at_offset(\"Requirement labeled debt\"",
                     "return follow_feature(", "at_offset(\"general application Requirement\""):
            self.assertIn(rule, source)
        self.assertEqual(source.count("def with_room("), 1)
