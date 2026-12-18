"""Stalls seen on a running project: a Question under work, an idle lead, a developer waiting for access, a closed filing stage."""
import datetime
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kit.runtime import settings
from kit.runtime.dispatch import Refused, new_state, reserve
from kit.runtime.issue_team import admit_team, wake_architect

from test_broker_cli_destination import Fixture

DAY = datetime.date(2026, 12, 9)


class QuestionUnderWorkTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.native = runpy.run_path(str(scripts / "new_issue.py"))
        self.ordered = [dict(title="MVP%d" % n, duration=14,
                             startDate=(datetime.date(2026, 12, 7) + datetime.timedelta(days=14 * (n - 1))).isoformat())
                        for n in range(1, 4)]

    def place(self, kind, parent_kind):
        parent = self.native["Parent"](32, parent_kind, "MVP1")
        return self.native["iteration_for"](kind, ["question"], parent, self.ordered, DAY, dict, 150, None)[0]

    def test_a_question_about_a_requirement_under_work_is_filed_in_the_current_iteration(self):
        self.assertEqual(self.place("Question", "Requirement"), "MVP1")
        self.assertEqual(self.place("Question", "Feature"), "MVP1")

    def test_a_task_of_anything_but_a_requirement_is_still_kept_out_of_the_current_iteration(self):
        with self.assertRaisesRegex(self.native["Refusal"], "is the current iteration"):
            self.place("Task", "Feature")


class BoardDefaultTests(unittest.TestCase):
    def test_a_question_the_board_gave_its_default_status_is_finished_as_asked(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            writer = runpy.run_path(str(scripts / "new_issue.py"))
        settle = Mock(return_value=0)
        spec = SimpleNamespace(kind="Question", status="Asked", blockers=[], parent=32, body="Which?", body_file="/dev/null")
        spec._replace = lambda **changed: spec
        fakes = dict(train_merge_refusal=lambda *a: None, validate_remote=lambda *a: None, read_parent=lambda n: SimpleNamespace(kind="Requirement", number=32),
                     read_blockers=lambda *a: ([], {}), plan_iteration=lambda *a: ("MVP2", "rule", ("f", "i"), [], None),
                     removal_lines=lambda *a: [], expected_fields=lambda *a: {},
                     broker_question=lambda *a: dict(number=518, token="c" * 48), read_back=lambda n: dict(Status="Todo"),
                     settle=settle, make_links=lambda *a: None, iteration_moves=lambda *a: [])
        with patch.dict(writer["new_issue"].__globals__, fakes), \
                patch.object(writer["set_status"], "status_ids", return_value=("p", "s")), patch("builtins.print"):
            self.assertEqual(writer["new_issue"](spec, question="q"), 0)
        self.assertEqual(settle.call_args.args[0], 518)
        self.assertEqual(settle.call_args.args[2].status, "Asked")


class IdleLeadTests(unittest.TestCase):
    def test_a_security_verdict_recorded_after_the_lead_went_idle_resumes_it_once(self):
        state = new_state("org/repo")
        entry = dict(next="resume-existing-pr", pr=440, head="a" * 40)
        state.update(epoch=2, owner=dict(machine="local", terminal="director"), migrationInventory={"413": entry})
        channel = SimpleNamespace(cfg=dict(machine="local", worktree="/project"), enabled=lambda: True,
                                  broker=SimpleNamespace(capacity=None), store=Mock())
        lead = admit_team(channel, state, 413, 2)
        lead.update(status="acknowledged", terminal="t2")
        state["actions"]["sec"] = dict(id="sec", issue=413, status="settled", stage="security",
                                       architectRequest=dict(lead=lead["id"]))
        channel.store.read.return_value = (None, state)
        with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.herdr.find_launch", return_value="t2"), \
                patch("kit.runtime.issue_team.subprocess.run") as send:
            wake_architect(channel, Path(tmp), state, lead)
            self.assertEqual(send.call_count, 1)
            entry["securityReview"] = dict(action="sec", head="a" * 40, verdict="fail")
            for _ in range(2):
                wake_architect(channel, Path(tmp), state, lead)
            self.assertEqual(send.call_count, 2)
            # A permit to review the corrected candidate, granted while the lead waited, resumes it once more.
            state.setdefault("tasks", {})["413"] = dict(stage="plan", reviewRoute="review-corrected-candidate",
                                         reviewPermit=dict(candidate="c", receipt="r"))
            for _ in range(2):
                wake_architect(channel, Path(tmp), state, lead)
            self.assertEqual(send.call_count, 3)


class DeveloperBriefTests(unittest.TestCase):
    def test_a_developer_is_told_to_work_offline_and_never_to_wait(self):
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Fixture("development", scratch, task=dict(artifact="art"), plan=None)
            fixture.action.pop("plan")
            fixture.send()
            for words in ("no network", "/opt/process-pnpm-store", "never wait", "hosted CI and independent QA run it"):
                self.assertIn(words, fixture.brief)
            reviewer = Fixture("plan", scratch)
            reviewer.send()
            self.assertNotIn("/opt/process-pnpm-store", reviewer.brief)


class FilingBudgetTests(unittest.TestCase):
    def test_a_task_with_many_findings_keeps_filing_after_five(self):
        state = new_state("repo1")
        state["epoch"] = 3
        state["incidentalFindings"] = {"f%d" % n: dict(issue=12, status="awaiting-architect") for n in range(7)}
        for n in range(7):
            action = reserve(state, 12, "backlog-filing", "f%d" % n, 3)
            self.assertEqual(action["ordinal"], 1)
            action.update(status="settled", disposition="approved")
        self.assertEqual(len(state["stages"]["12/backlog-filing"]), 7)

    def test_one_finding_still_stops_after_five_interrupted_attempts(self):
        state = new_state("repo1")
        state["epoch"] = 3
        state["incidentalFindings"] = {"f": dict(issue=12, status="awaiting-architect")}
        for _ in range(5):
            reserve(state, 12, "backlog-filing", "f", 3).update(status="settled", disposition="interrupted")
        with self.assertRaisesRegex(Refused, "stage limit reached"):
            reserve(state, 12, "backlog-filing", "f", 3)


if __name__ == "__main__":
    unittest.main()
