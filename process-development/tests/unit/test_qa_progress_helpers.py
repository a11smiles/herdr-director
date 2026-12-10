import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.qa_progress import (find_container, granted_container, inspect_container, observe_runs,
                                     still_owned, stop_worker, worker_containers)

CONTAINER = "b" * 64
COMMANDS = "/run/process-grant/qa-commands.json"
PRIOR = dict(container=CONTAINER, pid=413, run="12345678-1234-1234-1234-123456789abc")
SELECTION = ("ps",)


class QaProgressHelperTests(unittest.TestCase):
    def test_find_container_requires_exactly_one_full_container_id(self):
        for label, listing, prior, expected in (
                ("one id", CONTAINER, None, (CONTAINER, None)),
                ("none with a prior test", "", PRIOR, (None, dict(state="exited", **PRIOR))),
                ("none without a prior test", "", None, (None, dict(state="unknown"))),
                ("several", CONTAINER + "\n" + "c" * 64, PRIOR, (None, dict(state="unknown"))),
                ("a short id", "abc", PRIOR, (None, dict(state="unknown")))):
            with self.subTest(label):
                self.assertEqual(find_container(Mock(return_value=listing), SELECTION, prior), expected)

    def test_inspect_container_reports_a_vanished_container_only_after_a_second_listing(self):
        info = dict(Id=CONTAINER)
        self.assertEqual(inspect_container(Mock(return_value=json.dumps([info])), SELECTION, CONTAINER, None), (info, None))
        failure = subprocess.CalledProcessError(1, "docker inspect")
        for label, listing, prior, expected in (
                ("gone with a prior test", "", PRIOR, dict(state="exited", **PRIOR)),
                ("gone without a prior test", "", None, dict(state="unknown")),
                ("gone for another container", "", dict(PRIOR, container="d" * 64), dict(state="unknown")),
                ("replaced meanwhile", "c" * 64, PRIOR, dict(state="unknown"))):
            with self.subTest(label):
                docker = Mock(side_effect=[failure, listing])
                self.assertEqual(inspect_container(docker, SELECTION, CONTAINER, prior), (None, expected))
        with self.assertRaises(subprocess.CalledProcessError):
            inspect_container(Mock(side_effect=[failure, CONTAINER]), SELECTION, CONTAINER, PRIOR)

    def test_granted_container_needs_the_worker_image_and_its_read_only_grant(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            cfg = dict(workerImage="image")
            mount = dict(Destination="/run/process-grant", Source=str(area / "grant"), RW=False)
            info = dict(Id=CONTAINER, Image="image", Mounts=[mount])
            for label, change, expected in (
                    ("granted", {}, True),
                    ("another id", dict(Id="c" * 64), False),
                    ("another image", dict(Image="other"), False),
                    ("writable grant", dict(Mounts=[dict(mount, RW=True)]), False),
                    ("another source", dict(Mounts=[dict(mount, Source=str(area / "x"))]), False),
                    ("another destination", dict(Mounts=[dict(mount, Destination="/x")]), False),
                    ("no mounts", dict(Mounts=[]), False)):
                with self.subTest(label):
                    self.assertIs(granted_container(dict(info, **change), CONTAINER, cfg, area), expected)

    def test_observe_runs_reports_the_first_live_run_or_the_exit_of_the_prior_run(self):
        running = dict(State=dict(Running=True))
        live = Mock(side_effect=["gone\n", "live\n"])
        self.assertEqual(observe_runs(live, CONTAINER, running, {"old": 1, "new": 2}, None, "r", COMMANDS),
                         dict(state="running", run="new", pid=2, container=CONTAINER))
        self.assertEqual(live.call_args.args[:3], ("exec", CONTAINER, "node"))
        for label, info, answer, prior, expected in (
                ("prior run gone", running, "gone", PRIOR, dict(state="exited", **PRIOR)),
                ("prior run unverifiable", running, "unknown", PRIOR, dict(state="unknown")),
                ("stopped container", dict(State=dict(Running=False)), "live", PRIOR, dict(state="exited", **PRIOR)),
                ("stopped container without a prior run", dict(State=dict(Running=False)), "live", None, dict(state="unknown")),
                ("other run gone", running, "gone", None, dict(state="unknown"))):
            with self.subTest(label):
                docker = Mock(return_value=answer)
                seen = {PRIOR["run"]: PRIOR["pid"]} if prior else {"other": 9}
                self.assertEqual(observe_runs(docker, CONTAINER, info, seen, prior, "r", COMMANDS), expected)
                self.assertEqual(docker.called, info["State"]["Running"])

    def test_still_owned_requires_the_same_epoch_owner_and_an_unreleased_settled_action(self):
        subject = dict(container=CONTAINER)
        state = dict(owner=dict(machine="m"), epoch=1)
        action = dict(status="settled", missingVerdict=dict(exitedTest=subject))
        live = dict(state, actions={"r": action})
        enabled = lambda: True
        self.assertTrue(still_owned(live, state, "r", subject, enabled))
        for label, change, flag in (
                ("disabled", {}, False),
                ("other owner", dict(owner=dict(machine="x")), True),
                ("other epoch", dict(epoch=2), True),
                ("retiring", dict(retirement=True), True),
                ("unsettled", dict(actions={"r": dict(action, status="running")}), True),
                ("released", dict(actions={"r": dict(action, capacityReleased=True)}), True),
                ("newer test", dict(actions={"r": dict(action, missingVerdict=dict(exitedTest=dict(container="c")))}), True),
                ("unknown receipt", dict(actions={}), True)):
            with self.subTest(label):
                self.assertFalse(still_owned(dict(live, **change), state, "r", subject, lambda: flag))

    def test_worker_containers_and_stop_worker_stop_only_the_receipts_container(self):
        cfg = dict(project="p")
        run = Mock(return_value=Mock(stdout=CONTAINER + "\n"))
        with unittest.mock.patch("kit.runtime.qa_progress.subprocess.run", run):
            self.assertEqual(worker_containers(cfg, "r", CONTAINER), [CONTAINER])
        self.assertIn("label=process.worker.project=p", run.call_args.args[0])
        store = Mock(read=Mock(return_value=(0, {})))
        for label, listings, owned, stopped, expected in (
                ("stopped and gone", [CONTAINER, ""], True, True, True),
                ("already gone", ["", ""], True, False, True),
                ("survives the stop", [CONTAINER, CONTAINER], True, True, False),
                ("ownership lost", [CONTAINER], False, False, False)):
            with self.subTest(label):
                run = Mock(side_effect=[Mock(stdout=item) for item in listings[:1]] + [Mock()] * stopped
                           + [Mock(stdout=item) for item in listings[1:]])
                with unittest.mock.patch("kit.runtime.qa_progress.subprocess.run", run):
                    self.assertIs(stop_worker(cfg, store, "r", CONTAINER, lambda live: owned), expected)
                self.assertEqual(any(call.args[0][1] == "stop" for call in run.call_args_list), stopped)


if __name__ == "__main__":
    unittest.main()
