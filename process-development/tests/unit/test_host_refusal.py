"""GitHub that does not start hosted jobs is an account condition: Tasks and trains wait, one Alert asks the owner, a probe ends it."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import gate_findings as gates
from kit.runtime import host_refusal as hr
from kit.runtime import promotion_record as pr
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

HEAD = "a" * 40
BILLING = "The job was not started because recent account payments have failed or your spending limit needs to be increased."
CFG = dict(project="o/r", machine="m", witness="/nonexistent/head")


def job(steps=(), conclusion="failure", status="completed"):
    return dict(conclusion=conclusion, status=status, steps=list(steps))


def host(jobs, notes=None):
    """A read() of the host: jobs by id, and the annotation every unstarted job carries."""
    def read(argv):
        path = argv[-1]
        if path.endswith("/annotations"):
            return [dict(annotation_level="failure", message=notes if notes is not None else BILLING)]
        return jobs[int(path.rsplit("/", 1)[1])]
    return Mock(side_effect=read)


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        hr._said.clear()

    def test_a_failed_job_with_no_steps_and_a_failure_annotation_is_one_the_host_never_started(self):
        read = host({123: job(), 124: job(steps=[dict(name="Unit tests")]), 125: job(conclusion="success")})
        self.assertEqual(hr.refusal("o/r", 123, read=read), BILLING)
        self.assertIsNone(hr.refusal("o/r", 124, read=read))
        self.assertIsNone(hr.refusal("o/r", 125, read=read))
        # the host's word about a completed job is read once
        hr.refusal("o/r", 123, read=read)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(hr.run_refusal("o/r", 7, read=Mock(return_value=dict(jobs=[dict(id=123, **job())]))), BILLING)

    def test_a_check_that_failed_before_the_host_recovered_is_stale_and_one_after_it_still_stands(self):
        state = dict(hostRefused=dict(clearedAt=1000))
        self.assertFalse(hr.held(state, dict(completedAt=999)))
        self.assertTrue(hr.held(state, dict(completedAt=1000)))
        self.assertTrue(hr.held({}, dict(completedAt=5)))

    def test_failed_checks_carry_the_hosts_word_and_a_refused_job_is_no_finding_of_the_code(self):
        rows = dict(check_runs=[dict(id=123, name="verify", status="completed", conclusion="failure", app=dict(slug="github-actions"),
                                     html_url="u", completed_at="1970-01-01T00:16:40Z")])

        def read(argv):
            path = argv[-1]
            if "check-runs?" in path:
                return [rows]
            if path.endswith("/annotations"):
                return [dict(annotation_level="failure", message=BILLING)]
            return dict(run_id=9, run_attempt=1, status="completed", conclusion="failure", steps=[])
        found = gates.failed_checks(dict(slug="o/r"), HEAD, read=read, log=Mock())
        self.assertEqual((found[0]["hostRefused"], found[0]["real"], found[0]["completedAt"]), (BILLING, False, 1000))


class RouteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name) / "head.pr-evidence"

    def state(self, **held):
        task = dict(stage="verify-task-completion", active=None, correction=None, artifact="dev", resolved=[],
                    publication=dict(pr=456, head=HEAD), prReceipt="pr1", approvedPlan="plan", ownerTurns=dict(development=1))
        return dict(tasks={"123": task}, actions=dict(dev=dict(head=HEAD)), **held)

    def route(self, state, rows, **kw):
        rerun, reopen = Mock(), Mock()
        result = dict(next="resolve-task-gates", head=HEAD, failed=["checks"])
        changes = gates.route(dict(slug="o/r", branch="main"), state, 123, self.storage, result, measure=Mock(return_value=rows),
                              rerun=rerun, comments=Mock(), reran=set(), files=Mock(return_value=["a.test.ts"]), reopen=reopen, now=2000, **kw)
        return changes, rerun, reopen

    def failed(self, name, run, at=1500):
        return dict(name=name, conclusion="failure", url="u", run=run, attempt=1, step=None, failing=[], excerpt="", real=False,
                    hostRefused=BILLING, completedAt=at)

    def test_checks_the_host_refused_make_the_task_wait_with_no_correction_rerun_reopen_or_decision(self):
        changes, rerun, reopen = self.route(self.state(), [self.failed("verify", 50), self.failed("validate", 51)])
        self.assertEqual(set(changes), {"completionCheck"})
        check = changes["completionCheck"]
        self.assertEqual((check["next"], check["hostRefused"], check["runs"], check["checks"]),
                         ("await-task-checks", BILLING, [50, 51], ["validate", "verify"]))
        rerun.assert_not_called()
        reopen.assert_not_called()
        # once the host recovered, a check that failed before that is run again like any other, paced by the caller
        again, rerun, reopen = self.route(self.state(hostRefused=dict(clearedAt=2000)), [self.failed("verify", 50, at=1500)])
        rerun.assert_called_once_with("o/r", 50)
        self.assertEqual(again["completionCheck"]["next"], "await-task-checks")
        self.assertNotIn("hostRefused", again["completionCheck"])

    def test_a_refused_check_beside_a_real_failure_is_left_out_of_the_finding(self):
        real = dict(name="unit", conclusion="failure", url="u", run=52, attempt=1, step="Unit", failing=["FAIL a.test.ts"],
                    excerpt="FAIL a.test.ts", real=True)
        changes, rerun, reopen = self.route(self.state(), [self.failed("verify", 50), real])
        self.assertEqual(changes["stage"], "development")
        packet = json.loads(Path(self.storage / changes["correction"]).read_bytes())
        self.assertEqual([row["name"] for row in packet["checks"]], ["unit"])
        rerun.assert_not_called()


class SweepTests(unittest.TestCase):
    def setUp(self):
        hr._said.clear()
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m", terminal="t1"), tasks={}, actions={}, questions={})
        for number, pr_number in (("123", 456), ("124", 457)):
            self.store.state["tasks"][number] = dict(
                stage="verify-task-completion", publication=dict(pr=pr_number, head=HEAD),
                completionCheck=dict(next="await-task-checks", head=HEAD, hostRefused=BILLING, runs=[int(number)]))
        self.binding = dict(slug="o/r")
        self.said = []
        self.queue = Mock(return_value="k" * 64)
        self.rerun, self.reopen = Mock(), Mock()

    def sweep(self, now, read=None, member=lambda state, task: False):
        hr.sweep(CFG, self.store, self.binding, rerun=self.rerun, reopen=self.reopen, member=member, queue=self.queue,
                 read=read, clock=lambda: now, out=self.said.append)

    def test_one_alert_is_raised_for_the_project_however_many_pull_requests_wait(self):
        self.sweep(1000)
        self.sweep(1100)
        self.queue.assert_called_once()
        packet, ruling = self.queue.call_args.args[3:5]
        self.assertEqual((packet["issue"], packet["options"], ruling["reason"]),
                         (None, ["fixed"], "GitHub Actions is not starting jobs on o/r"))
        self.assertIn(BILLING, packet["evidence"])
        self.assertIn("2 pull requests wait", packet["evidence"])
        self.assertEqual(self.store.state["hostRefused"]["alert"], "k" * 64)
        self.rerun.assert_not_called()
        self.assertEqual(len(self.said), 1)

    def test_the_condition_is_probed_with_one_check_every_ten_minutes_and_ends_when_a_job_starts(self):
        self.sweep(1000)
        self.sweep(1000 + hr.PROBE_EVERY)
        self.rerun.assert_called_once_with("o/r", 123)
        probe = self.store.state["hostRefused"]["probe"]
        self.assertEqual((probe["key"], probe["pr"]), ("123", 456))
        refused = Mock(return_value=[dict(check_runs=[dict(id=9, app=dict(slug="github-actions"), started_at="1970-01-01T00:38:00Z",
                                                          completed_at="1970-01-01T00:38:08Z")])])
        self.sweep(1000 + hr.PROBE_EVERY + 30, read=self.reading(refused, job()))
        self.assertIsNone(self.store.state["hostRefused"]["probe"])
        self.assertIsNone(self.store.state["hostRefused"]["clearedAt"])
        self.sweep(1000 + 2 * hr.PROBE_EVERY + 60)
        self.assertEqual(self.rerun.call_count, 2)
        started = self.reading(refused, job(steps=[dict(name="Set up job")]))
        self.sweep(1000 + 2 * hr.PROBE_EVERY + 90, read=started)
        self.assertEqual(self.store.state["hostRefused"]["clearedAt"], 1000 + 2 * hr.PROBE_EVERY + 90)
        self.assertTrue(any("started a job" in line for line in self.said))

    def reading(self, runs, one):
        def read(argv):
            if "check-runs?" in argv[-1]:
                return runs.return_value
            if argv[-1].endswith("/annotations"):
                return [dict(annotation_level="failure", message=BILLING)]
            return one
        return Mock(side_effect=read)

    def test_the_owners_answer_probes_at_once_a_refused_rerun_takes_the_reopen_and_a_train_member_is_never_probed(self):
        self.sweep(1000)
        hr.apply(self.store.state, dict(action=hr.PREFIX + "1000"), "fixed", now=1010)
        self.rerun.side_effect = Refused("cannot be retried")
        self.sweep(1020, member=lambda state, task: task["publication"]["pr"] == 456)
        self.rerun.assert_called_once_with("o/r", 124)
        self.reopen.assert_called_once()
        self.assertEqual(self.reopen.call_args.args[0], "124")
        self.assertEqual(self.store.state["hostRefused"]["probe"]["pr"], 457)

    def test_a_condition_whose_every_waiting_pull_request_is_a_train_member_is_still_probed_by_a_rerun_and_never_reopened(self):
        self.sweep(1000)
        everyone = lambda state, task: True
        self.sweep(1000 + hr.PROBE_EVERY, member=everyone)
        self.rerun.assert_called_once_with("o/r", 123)
        self.assertEqual(self.store.state["hostRefused"]["probe"]["pr"], 456)
        self.store.state["hostRefused"]["probe"] = None
        self.rerun.side_effect = Refused("cannot be retried")
        self.sweep(1000 + 2 * hr.PROBE_EVERY, member=everyone)
        self.reopen.assert_not_called()
        self.assertEqual(self.store.state["hostRefused"]["probeAt"], 1000 + 2 * hr.PROBE_EVERY)

    def test_the_alert_is_current_only_while_the_condition_stands_and_a_new_condition_asks_again(self):
        self.sweep(1000)
        details = dict(action=hr.PREFIX + "1000")
        self.assertFalse(hr.stale(self.store.state, {}, details))
        self.store.state["hostRefused"]["clearedAt"] = 1200
        self.assertTrue(hr.stale(self.store.state, {}, details))
        self.sweep(1300)
        self.assertEqual(self.store.state["hostRefused"]["since"], 1300)
        self.assertEqual(self.queue.call_count, 2)
        self.assertEqual(hr.alert_text(dict(reason="t", evidence="e")), ("t", "e"))


class StrandedTests(unittest.TestCase):
    def setUp(self):
        hr._said.clear()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name) / "head.pr-evidence"
        self.store = MemoryStore()
        silent = [dict(name="verify", url="https://github.com/o/r/actions/runs/9/job/123", excerpt="", failing=[]),
                  dict(name="validate", url="https://github.com/o/r/actions/runs/8/job/124", excerpt="", failing=[])]
        self.digest = save_bytes(self.storage, json.dumps(dict(gate="checks", threads=[], checks=silent)).encode())
        self.store.state.update(project="o/r", owner=dict(machine="m", terminal="t1"), actions={"turn": dict(
            issue=123, status="acknowledged")}, tasks={"123": dict(
                stage="development", active="turn", correction=self.digest, gateCorrection=dict(head=HEAD, digest=self.digest),
                gateFindings=[self.digest], ownerTurns=dict(development=2, conformance=2, qa=2, completion=2),
                publication=dict(pr=456, head=HEAD))})
        self.read = host({123: job(), 124: job()})

    def test_a_task_sent_to_its_developer_for_jobs_the_host_never_started_returns_to_waiting_with_its_turns_credited(self):
        said = []
        hr.return_stranded(CFG, self.store, dict(slug="o/r"), self.storage, read=self.read, clock=lambda: 5000, out=said.append)
        task = self.store.state["tasks"]["123"]
        self.assertEqual((task["stage"], task["active"], task.get("correction"), task.get("gateCorrection"), task["gateFindings"]),
                         ("verify-task-completion", None, None, None, []))
        self.assertEqual(task["ownerTurns"], dict(development=1, conformance=1, qa=1, completion=1))
        # the turns are credited by lowering ownerTurns above; processFaultTurns now names only turns by id (see dispatch.process_fault_turns), none here
        self.assertEqual(task["processFaultTurns"], [])
        self.assertEqual((self.store.state["actions"]["turn"]["status"], self.store.state["actions"]["turn"]["disposition"]),
                         ("settled", "interrupted"))
        self.assertEqual(task["completionCheck"]["next"], "await-task-checks")
        self.assertIn("process's own fault", said[0])

    def test_a_correction_with_a_failure_text_or_a_job_with_steps_is_left_with_its_developer(self):
        for name, read in (("a job that ran", host({123: job(steps=[dict(name="Unit")]), 124: job()})),):
            with self.subTest(name):
                hr.return_stranded(CFG, self.store, dict(slug="o/r"), self.storage, read=read)
                self.assertEqual(self.store.state["tasks"]["123"]["stage"], "development")
        texted = save_bytes(self.storage, json.dumps(dict(gate="checks", threads=[], checks=[
            dict(name="verify", url="https://github.com/o/r/actions/runs/9/job/123", excerpt="FAIL a.test.ts", failing=["FAIL"])])).encode())
        self.store.state["tasks"]["123"]["correction"] = texted
        hr.return_stranded(CFG, self.store, dict(slug="o/r"), self.storage, read=self.read)
        self.assertEqual(self.store.state["tasks"]["123"]["stage"], "development")


class TrainTests(unittest.TestCase):
    def setUp(self):
        hr._said.clear()

    def test_a_train_whose_jobs_the_host_never_started_waits_and_is_not_rejected(self):
        link = "https://github.com/o/r/actions/runs/9/job/123"
        rows = [dict(name="verify", bucket="fail", link=link)]
        self.assertTrue(pr.host_refused("o/r", rows, read=host({123: job()})))
        hr._said.clear()
        self.assertFalse(pr.host_refused("o/r", rows, read=host({123: job(steps=[dict(name="x")])})))
        self.assertFalse(pr.host_refused("o/r", [dict(name="verify", bucket="fail")], read=host({})))
        train = dict(pr=17, head=HEAD, base="b" * 40, body="c" * 64)
        reply = Mock(returncode=1, stdout=json.dumps(rows))
        with patch.object(pr, "host_refused", return_value=True):
            self.assertFalse(pr.current_train_checks(dict(slug="o/r", project={}), train, Mock(return_value=reply)))
        spent = lambda args: dict(status="completed", run_attempt=pr.VALIDATION_RERUNS + 1)
        with patch.object(pr, "host_refused", return_value=False), self.assertRaises(pr.TrainRejected):
            pr.current_train_checks(dict(slug="o/r", project={}), train, Mock(return_value=reply), read=spent)

    def test_the_hosted_train_validation_waits_for_the_host_instead_of_being_rejected_after_its_reruns(self):
        run = dict(id=9, run_number=3, run_attempt=4, status="completed", conclusion="failure", created_at="2026-12-20T00:00:00Z",
                   path=".github/workflows/trusted-train.yml")
        changed = "2026-12-20T00:00:00Z"
        with patch.object(pr, "train_validation_runs", return_value=[run]), \
                patch("kit.runtime.host_refusal.run_refusal", return_value=BILLING):
            said = pr.recover_train_validation("o/r", dict(pr=17, head=HEAD, base="b" * 40, body="c" * 64), changed,
                                               read=Mock(), write=Mock())
        self.assertIn("not being started by GitHub", said)


if __name__ == "__main__":
    unittest.main()
