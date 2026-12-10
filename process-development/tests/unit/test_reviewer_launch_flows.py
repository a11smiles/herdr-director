import copy
import hashlib
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import reviewer_launch
from kit.runtime.authority import canonical
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import ReviewEvidenceChanged, ReviewTargetChanged
from test_effects import MemoryStore

HEAD = "a" * 40
SPEC = dict(harness="codex", role="reviewer", model="m")


def entered(test, **names):
    mocks = {}
    for name, value in names.items():
        mock = Mock(side_effect=value) if callable(value) else Mock(return_value=value)
        context = patch.object(reviewer_launch, name, mock)
        test.addCleanup(context.stop)
        context.start()
        mocks[name] = mock
    return mocks


class SendReviewerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name) / "work" / "checkout"
        (self.target.parent / "grant").mkdir(parents=True)
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="director")
        self.action = dict(id="r" * 64, epoch=1, stage="delivery-review", issue=7, criteria=["c"], status="reserved")
        self.store.state["actions"][self.action["id"]] = dict(self.action)
        self.cfg = dict(project="o/r", machine="m", checkoutRoot="/co", workerImage="img", worktree="/wt")
        self.m = entered(self, checkout=self.target, provision=["inference"], release=None, worker_argv=["docker", "run"],
                         mount_checkout=lambda worker, image, target, writable: worker + ["mounted"],
                         issue_grant=lambda cfg, action, worker, **kw: worker + ["granted"],
                         governed_command=lambda spec, worker, image, grant: worker + ["governed"],
                         helper=["herdr", "open"], launched="terminal-9", name_desktop_worker=None)
        patcher = patch.object(reviewer_launch.subprocess, "check_output", return_value='{"address":"terminal-9"}')
        self.output = patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, spec=SPEC, files=None, source=None, action=None, enabled=lambda: True, writable=False):
        self.sent = getattr(self, "sent", 0) + 1
        return reviewer_launch.send_reviewer(self.cfg, self.store, enabled, source or dict(root="/src"), HEAD, spec,
                                             ["codex"], files or {f"packet-{self.sent}.json": b"{}"}, action or self.action,
                                             writable=writable)

    def test_the_worker_receives_read_only_grant_files_and_is_opened_beside_its_director(self):
        self.assertEqual(self.send(files={"a.json": b"1", "b.patch": b"2"}), "terminal-9")
        grant = self.target.parent / "grant"
        self.assertEqual((grant / "a.json").read_bytes(), b"1")
        self.assertEqual((grant / "b.patch").stat().st_mode & 0o777, 0o444)
        self.m["checkout"].assert_called_once_with("/co", "/src", "o/r", self.action["id"], HEAD, writable=False,
                                                     branch=None)
        helper = self.m["helper"].call_args
        self.assertEqual(helper.args[0], "director")
        self.assertEqual(helper.args[1], "review-" + self.action["id"][:20])
        self.assertEqual(helper.args[4], ["docker", "run", "mounted", "granted", "governed"])
        self.assertEqual(helper.kwargs, dict(project="o/r", issue=7, role="reviewer"))
        self.m["name_desktop_worker"].assert_called_once_with(["herdr", "open"], "terminal-9")
        self.m["provision"].assert_not_called()
        self.send(spec=dict(SPEC, localInference={"x": 1}))
        self.m["provision"].assert_called_once()
        self.assertEqual(self.m["helper"].call_args.args[4], ["inference", "mounted", "granted", "governed"])

    def test_repair_and_prior_work_reviews_fetch_their_references_into_the_checkout(self):
        fetch = patch("kit.runtime.train_source.git").start()
        self.addCleanup(patch.stopall)
        repair = dict(self.action, repairPr=4, trainRejection=True)
        self.send(action=repair, source=dict(root="/src", repairReference=dict(repository="/ref", revision="rev")))
        self.assertEqual(fetch.call_args.args[0], self.target)
        self.assertEqual(fetch.call_args.args[-1], "rev:refs/process/repair-target")
        self.assertEqual(self.m["issue_grant"].call_args.kwargs, dict(base=HEAD, criteria=["c"], lane=None))
        fetch.reset_mock()
        prior = dict(self.action, stage="prior-work-review")
        self.send(action=prior, source=dict(root="/src", priorWorkRefs=["refs/a", "refs/b"]))
        self.assertEqual(fetch.call_args.args[-2:], ("refs/a:refs/a", "refs/b:refs/b"))
        fetch.reset_mock()
        self.send(action=prior, source=dict(root="/src", priorWorkRefs=[]))
        fetch.assert_not_called()

    def test_a_launch_that_loses_ownership_or_fails_midway_releases_everything_it_prepared(self):
        for name, enabled, change, message in (("paused", lambda: False, None, "no longer owns"),
                                               ("machine", lambda: True, dict(owner=dict(machine="x", terminal="t")),
                                                "no longer owns"),
                                               ("status", lambda: True, dict(status="settled"), "no longer owns")):
            with self.subTest(name):
                store = MemoryStore()
                store.state["owner"] = dict(machine="m", terminal="t")
                store.state["actions"][self.action["id"]] = dict(self.action)
                if change and "owner" in change:
                    store.state["owner"] = change["owner"]
                elif change:
                    store.state["actions"][self.action["id"]].update(change)
                self.store = store
                with self.assertRaisesRegex(Refused, message):
                    self.send(enabled=enabled)
        self.m["checkout"].assert_not_called()
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.store.state["actions"][self.action["id"]] = dict(self.action)
        (self.target.parent / "grant/key").write_text("secret")
        self.m["helper"].side_effect = RuntimeError("herdr down")
        with self.assertRaisesRegex(RuntimeError, "herdr down"):
            self.send()
        self.m["release"].assert_called_once_with(self.target.parent, "o/r", self.action["id"])
        self.assertFalse((self.target.parent / "grant/key").exists())


class TrainProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Path(self.tmp.name) / "evidence"
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.body = "train description"
        stdout = save_bytes(self.storage, b'{"measured": true}')
        self.packet = dict(pr=9, head=HEAD, branch="train", body=hashlib.sha256(self.body.encode()).hexdigest(),
                           report={}, commands={"check": dict(stdout=stdout), "silent": {}})
        self.job = dict(provenance=save_bytes(self.storage, canonical(self.packet)), publication={})
        self.cfg = dict(machine="m", worktree="/wt", project="o/r",
                        targets={"delivery-review": SPEC, "train-provenance": dict(SPEC, role="prov")})
        self.m = entered(self, project_binding=dict(slug="o/r"), admit_provenance=lambda state, *a, **k: dict(id="new"),
                         read_draft=dict(body=self.body), deliver_train_review="delivered")

    def launch(self, **job):
        return reviewer_launch.launch_train_provenance(self.cfg, self.store, None, lambda: True, "slot",
                                                       dict(self.job, **job), self.storage, read=Mock())

    def test_a_new_assignment_carries_the_description_and_every_measured_command_output(self):
        self.assertEqual(self.launch(), "delivered")
        args = self.m["deliver_train_review"].call_args
        files, spec, head = args.args[9], args.args[7], args.args[10]
        self.assertEqual(sorted(files), ["assignment-evidence.json", "check.json", "description.md", "packet.json"])
        self.assertEqual((files["check.json"], files["description.md"], head), (b'{"measured": true}', self.body.encode(), HEAD))
        self.assertEqual(spec["role"], "prov")
        self.assertEqual(args.args[5][1], "train-provenance")
        self.assertEqual(json.loads(files["assignment-evidence.json"])["evidence"], self.job["provenance"])
        promotion = self.launch(publication=dict(promotion=True))
        self.assertEqual(self.m["deliver_train_review"].call_args.args[5][1], "promotion-provenance")
        self.assertEqual(self.m["deliver_train_review"].call_args.args[7]["role"], "reviewer")
        self.assertEqual(self.m["read_draft"].call_args.kwargs, dict(require_draft=False))
        self.assertEqual(promotion, "delivered")

    def test_changed_descriptions_paused_dispatch_and_recorded_actions_never_open_another_worker(self):
        with patch.object(reviewer_launch, "read_draft", return_value=dict(body="edited")), \
                self.assertRaisesRegex(ReviewEvidenceChanged, "description changed"):
            self.launch()
        self.m["deliver_train_review"].assert_not_called()
        self.assertIsNone(reviewer_launch.launch_train_provenance(self.cfg, self.store, None, lambda: False, "slot",
                                                                  self.job, self.storage))
        self.store.state["actions"]["new"] = dict(id="new")
        self.assertEqual(self.launch(), dict(id="new"))
        self.m["deliver_train_review"].assert_not_called()
        self.m["admit_provenance"].side_effect = lambda *a, **k: (_ for _ in ()).throw(Refused("job moved"))
        with self.assertRaisesRegex(Refused, "job moved"):
            self.launch()
        self.cfg["machine"] = "other"
        with self.assertRaisesRegex(Refused, "paused or ownership"):
            reviewer_launch.launch_train_provenance(self.cfg, self.store, None, lambda: True, "slot", self.job,
                                                    self.storage)


class PrincipalReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Path(self.tmp.name) / "evidence"
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        patch_one = save_bytes(self.storage, b"diff one")
        train = save_bytes(self.storage, b"diff train")
        self.packet = dict(pr=9, head=HEAD, model="big", changes=[dict(pr=3, patch=patch_one)],
                           aggregate=dict(patch=train))
        self.job = dict(preparation=dict(principalEvidence=save_bytes(self.storage, canonical(self.packet))),
                        promotion="observed")
        spec = dict(harness="claude", role="principal-security-architect", model="big")
        self.cfg = dict(machine="m", worktree="/wt", targets={"principal-review": spec})
        self.m = entered(self, project_binding=dict(slug="o/r"), admit_principal=lambda state, *a, **k: dict(id="new"),
                         deliver_train_review="delivered", registered_models=["big", "alt"])

    def launch(self, observe=lambda binding, slot: "observed", enabled=lambda: True):
        return reviewer_launch.launch_principal(self.cfg, self.store, None, enabled, "slot", self.job, self.storage, observe)

    def test_the_principal_reads_every_selected_patch_and_the_assembled_train_diff(self):
        self.assertEqual(self.launch(), "delivered")
        args = self.m["deliver_train_review"].call_args.args
        files = args[9]
        self.assertEqual(sorted(files), ["assignment-evidence.json", "packet.json", "pr-3.patch", "train.patch"])
        self.assertEqual((files["pr-3.patch"], files["train.patch"]), (b"diff one", b"diff train"))
        self.assertEqual((args[5][1], args[7]["model"], args[10]), ("principal-review", "big", HEAD))
        args[11]()
        self.launch(observe=lambda binding, slot: "different")
        with self.assertRaisesRegex(ReviewEvidenceChanged, "train changed"):
            self.m["deliver_train_review"].call_args.args[11]()

    def test_an_unvetted_model_a_wrong_role_or_a_paused_broker_opens_no_worker(self):
        self.assertIsNone(self.launch(enabled=lambda: False))
        self.m["registered_models"].return_value = ["alt"]
        with self.assertRaisesRegex(Refused, "vetted model"):
            self.launch()
        self.m["registered_models"].return_value = ["big"]
        self.cfg["targets"]["principal-review"]["role"] = "other"
        with self.assertRaisesRegex(Refused, "vetted model"):
            self.launch()
        self.cfg["targets"]["principal-review"]["role"] = "principal-security-architect"
        self.store.state["actions"]["new"] = dict(id="new")
        self.assertEqual(self.launch(), dict(id="new"))
        self.m["deliver_train_review"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
