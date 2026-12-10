import json
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.qa_progress import command_state, release_stalled_qa
from kit.runtime.worker_receipts import action_area
from test_effects import MemoryStore


class QaCommandStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(checkoutRoot=temp.name, project="example/glory", workerImage="image")
        self.receipt = "a" * 64
        self.container = "b" * 64
        self.subject = dict(container=self.container, pid=413, run="12345678-1234-1234-1234-123456789abc")
        self.area = action_area(self.cfg, self.receipt)
        (self.area / "outbox").mkdir(parents=True)

    def test_an_unobserved_command_stays_unknown_without_contacting_docker(self):
        run = Mock(side_effect=AssertionError("no QA report exists"))
        self.assertEqual(command_state(self.cfg, self.receipt, run=run), {"state": "unknown"})

    def test_running_requires_a_matching_command_in_the_granted_container(self):
        report = dict(receipt=self.receipt, state="running", pid=self.subject["pid"], run=self.subject["run"])
        (self.area / "outbox" / f"test-{report['run']}.json").write_text(json.dumps(report))
        info = dict(Id=self.container, Image="image", State=dict(Running=True),
                    Mounts=[dict(Destination="/run/process-grant", Source=str(self.area / "grant"), RW=False)])
        run = Mock(side_effect=[Mock(stdout=self.container), Mock(stdout=json.dumps([info])), Mock(stdout="live")])
        self.assertEqual(command_state(self.cfg, self.receipt, run=run), dict(state="running", **self.subject))
        self.assertEqual(run.call_args.args[0][-3:], ["413", report["run"], self.receipt])
        with self.subTest("a container with another image or without the read-only grant is not trusted"):
            for changed in (dict(Image="other"), dict(Mounts=[dict(info["Mounts"][0], RW=True)]),
                            dict(Mounts=[dict(info["Mounts"][0], Source=str(self.area / "elsewhere"))])):
                run = Mock(side_effect=[Mock(stdout=self.container), Mock(stdout=json.dumps([dict(info, **changed)]))])
                self.assertEqual(command_state(self.cfg, self.receipt, run=run), dict(state="unknown"))
        with self.subTest("a prior observation is only trusted for the same container"):
            run = Mock(side_effect=[Mock(stdout=self.container), Mock(stdout=json.dumps([info]))])
            self.assertEqual(command_state(self.cfg, self.receipt, dict(self.subject, container="d" * 64), run=run),
                             dict(state="unknown"))
        with self.subTest("a stopped container reports the previously observed command as exited"):
            stopped = dict(info, State=dict(Running=False))
            run = Mock(side_effect=[Mock(stdout=self.container), Mock(stdout=json.dumps([stopped]))])
            self.assertEqual(command_state(self.cfg, self.receipt, self.subject, run=run),
                             dict(state="exited", **self.subject))
            run = Mock(side_effect=[Mock(stdout=self.container), Mock(stdout=json.dumps([stopped]))])
            self.assertEqual(command_state(self.cfg, self.receipt, run=run), dict(state="unknown"))
        lead="c"*64
        space=action_area(self.cfg,lead)/"grant"
        info["Mounts"][0]["Source"]=str(space)
        run=Mock(side_effect=[Mock(stdout=self.container),Mock(stdout=json.dumps([info])),Mock(stdout="live")])
        self.assertEqual(command_state(self.cfg,self.receipt,lead=lead,run=run)["state"],"running")
        self.assertIn("label=process.worker="+lead,run.call_args_list[0].args[0])
        self.assertIn("/run/process-grant/team-stages/"+self.receipt+"/grant/qa-commands.json",run.call_args.args[0])

    def test_container_removed_during_inspection_is_confirmed_before_reporting_exit(self):
        for readback, expected in [("", dict(state="exited", **self.subject)), ("c"*64, dict(state="unknown"))]:
            with self.subTest(readback=readback):
                run = Mock(side_effect=[Mock(stdout=self.container), subprocess.CalledProcessError(1, "docker inspect"),
                                        Mock(stdout=readback)])
                self.assertEqual(command_state(self.cfg, self.receipt, self.subject, run=run), expected)
                self.assertEqual(run.call_args_list[0], run.call_args_list[-1])
        with self.subTest("an inspection failure for a container that is still listed is not hidden"):
            run = Mock(side_effect=[Mock(stdout=self.container), subprocess.CalledProcessError(1, "docker inspect"),
                                    Mock(stdout=self.container)])
            with self.assertRaises(subprocess.CalledProcessError):
                command_state(self.cfg, self.receipt, self.subject, run=run)
        with self.subTest("no or several containers: the prior command is exited only when none remain"):
            for listing, prior, expected in [("", self.subject, dict(state="exited", **self.subject)), ("", None, dict(state="unknown")),
                                             (self.container + "\n" + "c" * 64, self.subject, dict(state="unknown"))]:
                self.assertEqual(command_state(self.cfg, self.receipt, prior, run=Mock(return_value=Mock(stdout=listing))), expected)


class QaWorkerRetirementTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "worker", "terminal": "t1"}
        self.cfg = {"project": self.store.state["project"], "machine": "worker"}
        self.subject = dict(run="qa-run", pid=123, container="b" * 64)
        self.receipt = "a" * 64
        self.store.state["actions"][self.receipt] = dict(status="settled", missingVerdict=dict(exitedTest=self.subject))

    def release(self, enabled, inspect, docker):
        with patch("kit.runtime.qa_progress.command_state", side_effect=inspect), patch("kit.runtime.qa_progress.subprocess.run", docker):
            release_stalled_qa(self.cfg, self.store, self.receipt, enabled)

    def test_confirmed_exit_releases_only_its_worker_capacity_once(self):
        container = self.subject["container"]
        docker = Mock(side_effect=[Mock(stdout=container), Mock(), Mock(stdout="")])
        inspect = Mock(return_value=dict(state="exited", **self.subject))
        self.release(lambda: True, inspect, docker)
        self.release(lambda: True, inspect, docker)
        self.assertEqual(docker.call_args_list[1].args[0], ["docker", "stop", "--time", "5", container])
        self.assertEqual(self.store.state["actions"][self.receipt]["capacityReleased"], dict(container=container, grantRetained=True))
        self.assertEqual(self.store.tip, 1)
        with self.subTest("a container that is already gone is not stopped but still releases capacity"):
            del self.store.state["actions"][self.receipt]["capacityReleased"]
            gone = Mock(side_effect=[Mock(stdout=""), Mock(stdout="")])
            self.release(lambda: True, inspect, gone)
            self.assertEqual(gone.call_count, 2)
            self.assertIn("capacityReleased", self.store.state["actions"][self.receipt])
        with self.subTest("a container that survives its stop keeps its capacity"):
            del self.store.state["actions"][self.receipt]["capacityReleased"]
            survives = Mock(side_effect=[Mock(stdout=container), Mock(), Mock(stdout=container)])
            self.release(lambda: True, inspect, survives)
            self.assertNotIn("capacityReleased", self.store.state["actions"][self.receipt])
        with self.subTest("ownership lost after the stop leaves the action untouched"):
            owned = iter([True, True, False])
            self.release(lambda: next(owned), inspect, Mock(side_effect=[Mock(stdout=container), Mock(), Mock(stdout="")]))
            self.assertNotIn("capacityReleased", self.store.state["actions"][self.receipt])
        self.store.state["actions"][self.receipt].pop("capacityReleased",None)
        self.store.state["actions"][self.receipt]["architectRequest"]=dict(lead="lead",selfStage="qa")
        docker.reset_mock()
        self.release(lambda:True,inspect,docker)
        docker.assert_not_called()

    def test_a_running_or_unverified_command_retains_the_worker(self):
        for state in ("unknown", "running"):
            with self.subTest(state=state):
                self.release(lambda: True, Mock(return_value=dict(state=state)), Mock(side_effect=AssertionError("unexpected stop")))
                self.assertEqual(self.store.tip, 0)

    def test_owner_replaced_during_container_lookup_cannot_stop_the_workers_container(self):
        def lookup(args, **kwargs):
            self.assertEqual(args[:2], ["docker", "ps"])
            self.store.state["owner"] = dict(machine="worker", terminal="t2")
            return Mock(stdout=self.subject["container"])
        self.release(lambda: True, Mock(return_value=dict(state="exited", **self.subject)), Mock(side_effect=lookup))
        self.assertNotIn("capacityReleased", self.store.state["actions"][self.receipt])
