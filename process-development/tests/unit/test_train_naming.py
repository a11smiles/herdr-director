"""A train's name and title state the promotion at which it merges: a promotion run ahead of its slot and a schedule
changed while a train is open both rename the open train."""
import contextlib
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch

from kit.runtime import job_cli, train_naming
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore

CONFIG = dict(branchPrefix="train/", timeZone="America/New_York", promotions=["01:30", "05:30", "09:30"])
BINDING = dict(slug="o/r", branch="main", project=dict(train=CONFIG))
PREFIX = "o/r/train-promotion/"
OLD = "train/2026-12-22-0130"
COMING = PREFIX + "2026-12-22T06:30:00+00:00"          # 01:30 in New York
RUN = datetime(2026, 12, 22, 3, 31, 12, tzinfo=timezone.utc)   # 22:31 on the 21st in New York, three hours early
RECORD = {"train": OLD, "base": "b" * 40, "head": "h" * 40, "included": [dict(pr=7, head="a" * 40)]}


def body(name=OLD):
    meta = json.dumps(dict(schemaVersion=1, train=name, prs=[dict(pr=7, head="a" * 40)]), indent=2)
    record = json.dumps(dict(RECORD, train=name), indent=2)
    return f"Preamble kept.\n\n## Included PRs\n- #7\n\n<!-- train-record v1\n{record}\n-->\n\n<!-- train-metadata:\n{meta}\n-->\n"


def pull(number, branch, text=None, draft=True):
    return dict(number=number, isDraft=draft, headRefName=branch, body=text if text is not None else body(branch),
                headRepository=dict(nameWithOwner="o/r"))


def host(*nodes):
    page = dict(data=dict(repository=dict(pullRequests=dict(nodes=list(nodes), pageInfo=dict(hasNextPage=False, endCursor=None)))))
    return Mock(return_value=page)


def runner(fail=()):
    calls = []
    def run(argv, **options):
        calls.append((argv, options))
        return Mock(returncode=1 if any(word in " ".join(argv) for word in fail) else 0, stderr="host said no")
    run.calls = calls
    return run


class RenamedBodyTests(unittest.TestCase):
    def test_both_blocks_state_the_new_name_and_the_rest_of_the_description_is_kept(self):
        new = "train/2026-12-21-2231"
        text = train_naming.renamed_body(body(), new)
        self.assertEqual(text.split("<!-- train-record")[0], body().split("<!-- train-record")[0])
        for marker, block in (("train-record v1", "record"), ("train-metadata:", "metadata")):
            found = text.split(f"<!-- {marker}\n")[1].split("\n-->")[0]
            self.assertEqual(json.loads(found)["train"], new)
        self.assertNotIn(OLD, text)

    def test_a_description_without_blocks_is_unchanged(self):
        self.assertEqual(train_naming.renamed_body("plain", "train/x"), "plain")


class RenameTests(unittest.TestCase):
    def test_the_branch_is_renamed_then_the_title_and_blocks_are_written(self):
        run = runner()
        train_naming.rename_train(BINDING, pull(50, OLD), "train/2026-12-21-2231", run=run)
        first, second = run.calls
        self.assertEqual(first[0][:5], ["gh", "api", "--method", "POST", f"repos/o/r/branches/{OLD.replace('/', '%2F')}/rename"])
        self.assertIn("new_name=train/2026-12-21-2231", first[0])
        sent = json.loads(second[1]["input"])
        self.assertEqual(sent["title"], "[train] 2026-12-21-2231: 1 PRs")
        self.assertIn('"train": "train/2026-12-21-2231"', sent["body"])

    def test_a_refused_branch_rename_stops_before_the_description_is_touched(self):
        run = runner(fail=("/rename",))
        with self.assertRaisesRegex(Refused, "could not be renamed.*host said no"):
            train_naming.rename_train(BINDING, pull(50, OLD), "train/x", run=run)
        self.assertEqual(len(run.calls), 1)


class BringForwardTests(unittest.TestCase):
    def test_a_promotion_run_ahead_of_its_slot_renames_the_train_to_its_own_minute_and_takes_that_slot(self):
        run, said = runner(), []
        slot = train_naming.bring_forward(BINDING, {}, COMING, RUN, read=host(pull(50, OLD)), run=run, say=said.append)
        self.assertEqual(slot, PREFIX + "2026-12-22T03:31:00+00:00")
        self.assertIn("/branches/train%2F2026-12-22-0130/rename", run.calls[0][0][4])
        self.assertIn("new_name=train/2026-12-21-2231", run.calls[0][0])
        self.assertEqual(len(said), 1)
        self.assertIn("renamed train/2026-12-22-0130 to train/2026-12-21-2231", said[0])

    def test_a_minute_already_taken_or_a_train_not_in_draft_is_refused_before_anything_is_renamed(self):
        run = runner()
        taken = {"jobs": {PREFIX + "2026-12-22T03:31:00+00:00": dict(state="complete")}}
        with self.assertRaisesRegex(Refused, "already complete"):
            train_naming.bring_forward(BINDING, taken, COMING, RUN, read=host(pull(50, OLD)), run=run)
        with self.assertRaisesRegex(Refused, "no draft train"):
            train_naming.bring_forward(BINDING, {}, COMING, RUN, read=host(pull(50, OLD, draft=False)), run=run)
        self.assertEqual(run.calls, [])


class CorrectNamesTests(unittest.TestCase):
    SLOT = "o/r/train-build/2026-12-22T01:12:00+00:00"       # 20:12 on the 21st in New York: the next promotion is 01:30

    def check(self, nodes, state=None, run=None, want="train/2026-12-22-0130"):
        said, run = [], run or runner()
        with patch.object(train_naming, "build_branch", return_value=want):
            lines = train_naming.correct_names(BINDING, state or {}, self.SLOT, read=host(*nodes), run=run, say=said.append)
        return lines, run

    def test_a_train_named_for_a_later_time_than_the_next_promotion_is_renamed_with_one_line(self):
        lines, run = self.check([pull(50, "train/2026-12-22-0930")])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0], "Train fault: train #50 is named train/2026-12-22-0930 but the next promotion is "
                                   "2026-12-22-0130; renamed to train/2026-12-22-0130")
        self.assertIn("new_name=train/2026-12-22-0130", run.calls[0][0])

    def test_a_train_named_for_a_time_on_no_schedule_is_renamed_and_a_train_named_for_the_next_one_is_not_touched(self):
        lines, run = self.check([pull(50, "train/2026-12-22-0200"), pull(51, "train/2026-12-22-0130")])
        self.assertEqual(len(lines), 1)
        self.assertIn("02:00 is on no promotion schedule", lines[0])
        lines, run = self.check([pull(51, "train/2026-12-22-0130")])
        self.assertEqual((lines, run.calls), ([], []))

    def test_a_train_being_promoted_or_whose_own_slot_has_passed_is_left_and_a_failed_rename_closes_it(self):
        working = {"jobs": {PREFIX + "2026-12-22T14:30:00+00:00": dict(job="train-promotion", state="reserved")}}
        self.assertEqual(self.check([pull(50, "train/2026-12-22-0930")], working)[0], [])
        past = [pull(50, "train/2026-12-21-0930")]
        self.assertEqual(self.check(past)[0], [])
        lines, run = self.check([pull(50, "train/2026-12-22-0930")], run=runner(fail=("/rename",)))
        self.assertIn("not renamed (", lines[0])
        self.assertIn("closed so that the next build carries its members", lines[0])
        self.assertEqual(run.calls[-1][0][:3], ["gh", "pr", "close"])


class NeverFailsABuildTests(unittest.TestCase):
    SLOT = "o/r/train-build/2026-12-22T01:12:00+00:00"

    def test_a_project_with_assembly_off_or_incomplete_settings_is_checked_in_silence(self):
        class Exit(Exception):
            code = 0
        said = io.StringIO()
        with patch.object(train_naming, "build_branch", side_effect=Exit(["assembly is off"])), contextlib.redirect_stderr(said):
            self.assertEqual(train_naming.correct_names(BINDING, {}, self.SLOT, read=host(), run=runner()), [])
            self.assertEqual(train_naming.correct_names(dict(slug="o/r", project={}), {}, self.SLOT), [])
        self.assertEqual(said.getvalue(), "")

    def test_any_other_failure_says_one_line_and_the_build_goes_on(self):
        said = io.StringIO()
        with patch.object(train_naming, "build_branch", side_effect=RuntimeError("boom")), contextlib.redirect_stderr(said):
            self.assertEqual(train_naming.correct_names(BINDING, {}, self.SLOT, read=host(), run=runner()), [])
        self.assertEqual(said.getvalue().count("Train name check pending boom"), 1)

    def test_an_early_run_on_a_project_without_train_settings_keeps_its_slot_and_reads_nothing(self):
        read, run = Mock(), runner()
        self.assertEqual(train_naming.bring_forward(dict(slug="o/r", project={}), {}, COMING, RUN, read=read), COMING)
        # and a promotion at its own slot is left exactly as it was
        at = datetime(2026, 12, 22, 6, 30, 5, tzinfo=timezone.utc)
        self.assertEqual(train_naming.bring_forward(BINDING, {}, COMING, at, read=read, run=run), COMING)
        read.assert_not_called()
        self.assertEqual(run.calls, [])


class SlotsTests(unittest.TestCase):
    def test_the_name_the_build_gives_is_the_name_the_check_expects_under_the_real_assembler(self):
        fixture = Path(__file__).resolve().parents[1] / "carried/scripts/tests/run_train_assemble.py"
        project = runpy.run_path(str(fixture))["project_with"](promotions=["01:30", "05:30"])
        binding = dict(slug=project["repository"]["slug"], branch="main", project=project)
        prefix, zone = project["train"]["branchPrefix"], project["train"]["timeZone"]
        said = []
        slot = binding["slug"] + "/train-build/2026-12-22T02:00:00+00:00"
        stale = pull(50, prefix + "2026-12-23-0530")
        stale["headRepository"] = dict(nameWithOwner=binding["slug"])
        lines = train_naming.correct_names(binding, {}, slot, read=host(stale), run=runner(), say=said.append)
        self.assertEqual(len(lines), 1)
        self.assertIn(f"renamed to {prefix}2026-12-22", lines[0])
        self.assertTrue(zone)


class EarlyRunTests(unittest.TestCase):
    """The promotion run by hand ahead of its slot (the fault): it merges under a name stating the time it merges."""

    def ask(self, bring, observe, now=RUN):
        store = MemoryStore()
        store.state["owner"] = dict(machine="m", terminal="t1")
        cfg = dict(project="o/r", machine="m", worktree="/fixture", trainEnabled=True)
        policy = dict(timezone="UTC", jobs={"train-promotion": dict(group="train", minutes=[0])})
        window = dict(terminal="t1", sinceMs=0)
        with patch.object(job_cli, "project_binding", return_value=BINDING), patch.object(job_cli, "schedules", return_value=policy), \
                patch.object(job_cli, "collect_job", side_effect=lambda *a, **k: dict(state="reserved", job="train-promotion")) as collect, \
                patch("kit.runtime.train_slots.next_promotion", return_value=(COMING, datetime(2026, 12, 22, 6, 30, tzinfo=timezone.utc))), \
                contextlib.redirect_stderr(io.StringIO()):
            rows = job_cli.collect_now(cfg, store, now, "train-promotion", observe=observe, bring=bring,
                                       director_window=lambda *_: window)
        return rows, collect

    def test_the_manual_promotion_takes_the_minute_slot_after_the_train_is_renamed(self):
        renamed = PREFIX + "2026-12-22T03:31:00+00:00"
        bring, observe = Mock(return_value=renamed), Mock(return_value=dict(train=dict(pr=50)))
        rows, collect = self.ask(bring, observe)
        self.assertEqual((rows[0]["slot"], rows[0]["started"]), (renamed, True))
        self.assertEqual(collect.call_args.args[5], renamed)
        self.assertEqual(observe.call_args.args[1], renamed)

    def test_a_train_that_cannot_be_renamed_starts_no_promotion_and_the_refusal_names_the_coming_slot(self):
        rows, collect = self.ask(Mock(side_effect=Refused("a train named x is already open")), Mock(return_value=dict(train=dict(pr=50))))
        self.assertEqual((rows[0]["started"], rows[0]["slot"]), (False, COMING))
        self.assertIn("already open", rows[0]["reason"])
        collect.assert_not_called()


class BuildPassTests(unittest.TestCase):
    def build(self, **options):
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), epoch=1)
        ready = dict(scanned=0, items=[], candidates=[], excluded=[])
        with patch.object(job_cli, "train_queue", Mock(return_value=ready)), patch.object(job_cli, "close_emptied_draft_train"), \
                patch.object(train_naming, "correct_names") as correct, contextlib.redirect_stderr(io.StringIO()):
            job_cli.collect_job(dict(machine="m", witness="/w"), store, store.state, BINDING, "train-build",
                                "o/r/train-build/2026-12-21T01:12:00+00:00", RUN, read_queue=Mock(), read_reviews=None,
                                read_questions=None, read_progress=Mock(), observe=Mock(), **options)
        return correct

    def test_the_hourly_build_checks_the_names_of_the_open_trains_before_it_reads_the_inventory(self):
        correct = self.build(read_riders=Mock())
        correct.assert_called_once()
        self.assertEqual(correct.call_args.args[2], "o/r/train-build/2026-12-21T01:12:00+00:00")

    def test_a_build_with_no_host_reader_reads_no_train(self):
        self.build().assert_not_called()


if __name__ == "__main__":
    unittest.main()
