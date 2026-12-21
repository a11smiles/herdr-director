"""promotion_rebuild.rebuild steps and publish_drops: the scheduled promotion's receipt-driven rebuild."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import promotion_rebuild as pr
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes

BASE, HEAD, MEMBER = "b" * 40, "d" * 40, "c" * 40
SLOT = "o/r/train-promotion/2026-12-01T10:00:00+00:00"


class RebuildStepTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        self.binding = dict(slug="o/r", branch="main")
        self.train = dict(pr=7, head=HEAD, base=BASE, merge="m" * 40)
        self.observation = dict(branch="train/x", train=self.train)
        self.fence = Mock()

    def step(self, candidate, **injected):
        """Run the one handler the candidate's step names, with the collaborators the case injects."""
        run = pr._Run(binding=self.binding, slot=SLOT, observation=self.observation, candidate=candidate,
                      storage=self.storage, image="img", lock=9, screen=injected.pop("screen", Mock()),
                      observe=injected.pop("observe", Mock()), fence=self.fence, capture=Mock(), assemble=Mock(),
                      build=Mock(), isolate=Mock(), publish=Mock(), metadata=Mock(), empty=Mock(), record=Mock(),
                      drop=Mock(), at=SLOT.rsplit("/", 1)[-1], train=self.train)
        run.riders = injected.pop("riders", lambda *args: {})
        run.__dict__.update(injected)
        return pr._STEP_HANDLERS.get(candidate["next"], pr._metadata_step)(run)

    def test_a_publication_that_reached_the_host_before_its_record_goes_on_at_the_metadata_step(self):
        from kit.runtime.authority import canonical
        built = dict(train="train/x", base=BASE, head=HEAD, included=[dict(pr=5, head=MEMBER)], dropped=[], runs=[])
        open_train = dict(self.train, merge=None)
        observation = dict(branch="train/x", train=open_train)
        candidate = dict(next="publish-promotion-build", assembly=save_bytes(self.storage, canonical(dict(record=built))))
        hosted = dict(built, runs=[dict(kind="build")])
        resumed = pr.published_before(self.binding, observation, candidate, self.storage, Mock(return_value=hosted))
        self.assertEqual(resumed["next"], "read-promotion-metadata")
        publication = resumed["publication"]
        self.assertEqual({key: publication[key] for key in ("pr", "branch", "head", "promotion")},
                         dict(pr=7, branch="train/x", head=HEAD, promotion=True))
        self.assertEqual(json.loads(read_plan(self.storage, publication["record"])), hosted)
        record = Mock(return_value=hosted)
        for name, seen, saved in (("another step", observation, dict(candidate, next="check-promotion-build")),
                                  ("no assembly", observation, dict(next="publish-promotion-build")),
                                  ("merged", self.observation, candidate),
                                  ("pushed nothing yet", dict(observation, train=dict(open_train, head=MEMBER)), candidate),
                                  ("base moved again", dict(observation, train=dict(open_train, base=MEMBER)), candidate)):
            with self.subTest(name):
                self.assertIsNone(pr.published_before(self.binding, seen, saved, self.storage, record))
        record.assert_not_called()
        # The branch was pushed and the description was not written yet: the hosted record is still the earlier one.
        earlier = Mock(return_value=dict(built, head=MEMBER))
        self.assertIsNone(pr.published_before(self.binding, observation, candidate, self.storage, earlier))

    def test_rebuild_routes_every_named_step_to_its_handler_and_anything_else_to_the_metadata_step(self):
        for step in sorted(pr.STEPS):
            with self.subTest(step), patch.dict(pr._STEP_HANDLERS, clear=False), \
                    patch.object(pr, "_metadata_step", return_value="metadata") as metadata:
                seen = Mock(return_value="handled")
                if step in pr._STEP_HANDLERS:
                    pr._STEP_HANDLERS[step] = seen
                answer = pr.rebuild(self.binding, SLOT, self.observation, dict(next=step), self.storage, "img", 9,
                                    "screen", "observe", self.fence, record="rec")
                if step in pr._STEP_HANDLERS:
                    run = seen.call_args.args[0]
                    self.assertEqual((answer, run.at, run.train, run.image, run.lock, run.record, run.screen),
                                     ("handled", "2026-12-01T10:00:00+00:00", self.train, "img", 9, "rec", "screen"))
                else:
                    self.assertEqual((answer, step), ("metadata", "read-promotion-metadata"))
                    self.assertEqual(metadata.call_args.args[0].candidate, dict(next=step))

    def test_the_refresh_step_captures_only_screened_undropped_ready_members(self):
        rows = [dict(pr=1, head="1" * 40), dict(pr=2, head="2" * 40), dict(pr=3, head="3" * 40)]
        checked = dict(screen=dict(joined=[dict(pr=1, head="1" * 40), dict(pr=2, head="2" * 40)]),
                       ready=dict(candidates=rows))
        screen = Mock(return_value=dict(evidence=save_bytes(self.storage, json.dumps(checked).encode())))
        capture = Mock(side_effect=lambda binding, slot, wanted, promotion: dict(prs=[dict(pr=r["pr"], head=r["head"]) for r in wanted]))
        candidate = dict(next="refresh-train-assembly", buildDrops={"2": dict(head="2" * 40)})
        _, refreshed = self.step(candidate, screen=screen, capture=capture)
        self.assertEqual([r["pr"] for r in capture.call_args.args[2]], [1])
        self.assertEqual(refreshed["next"], "assemble-promotion")
        self.assertEqual(json.loads(read_plan(self.storage, refreshed["rebuildInput"]))["prs"], [dict(pr=1, head="1" * 40)])
        self.fence.assert_called_once()
        with self.assertRaisesRegex(Refused, "Ready inventory changed during capture"):
            self.step(candidate, screen=screen, capture=Mock(return_value=dict(prs=[])))

    def test_the_promotion_records_each_pull_request_it_leaves_out_of_its_train_with_the_reason(self):
        rows = [dict(pr=n, head=str(n) * 40) for n in (1, 2, 3)]
        out = dict(issue=432, pr=621, head="6" * 40, reason="hosted-validator-cannot-verify", detail="older validator")
        checked = dict(screen=dict(joined=rows[:2]), ready=dict(candidates=rows, excluded=[out, dict(issue=5, reason="not-task")]))
        screen = Mock(return_value=dict(evidence=save_bytes(self.storage, json.dumps(checked).encode())))
        capture = Mock(side_effect=lambda binding, slot, wanted, promotion: dict(prs=[dict(pr=r["pr"], head=r["head"]) for r in wanted]))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            _, refreshed = self.step(dict(next="refresh-train-assembly"), screen=screen, capture=capture,
                                     riders=Mock(return_value={2: 9}))
        self.assertEqual(refreshed["excluded"], [dict(pr=2, head="2" * 40, issues=[], reason="riding"),
                                                 dict(pr=3, head="3" * 40, issues=[], reason="screening"),
                                                 dict(pr=621, head="6" * 40, issue=432, reason="hosted-validator-cannot-verify")])
        self.assertIn("leaves PR #621 out of its train: hosted-validator-cannot-verify", stderr.getvalue())
        _, kept = self.step(dict(next="read-promotion-metadata", publication={}, excluded=refreshed["excluded"]),
                            observe=Mock(return_value=self.observation), metadata=Mock(return_value="digest"))
        self.assertEqual((kept["next"], kept["excluded"]), ("reload-rebuilt-record", refreshed["excluded"]))

    def test_the_refresh_step_leaves_out_a_ready_pull_request_that_rides_a_later_open_train(self):
        rows = [dict(pr=n, head=str(n) * 40) for n in (1, 2, 3)]
        checked = dict(screen=dict(joined=rows), ready=dict(candidates=rows))
        screen = Mock(return_value=dict(evidence=save_bytes(self.storage, json.dumps(checked).encode())))
        capture = Mock(side_effect=lambda binding, slot, wanted, promotion: dict(prs=[dict(pr=r["pr"], head=r["head"]) for r in wanted]))
        riders = Mock(return_value={2: 9, 3: 9})
        _, refreshed = self.step(dict(next="refresh-train-assembly"), screen=screen, capture=capture, riders=riders)
        self.assertEqual([r["pr"] for r in capture.call_args.args[2]], [1])
        riders.assert_called_once_with(self.binding, 7, "train/x")
        failing = Mock(side_effect=Refused("GitHub returned an incomplete list of open trains"))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.step(dict(next="refresh-train-assembly"), screen=screen, capture=capture, riders=failing)
        self.assertEqual([r["pr"] for r in capture.call_args.args[2]], [1, 2, 3])
        self.assertIn("Open train read pending for the promotion rebuild Refused", stderr.getvalue())

    def test_the_assemble_step_stores_the_bundle_and_routes_an_empty_train_to_its_report(self):
        packet = dict(prs=[dict(pr=1, head="1" * 40)])
        for included, expected in ((True, "check-promotion-build"), (False, "report-empty-promotion")):
            with self.subTest(included=included):
                def assemble(binding, packet, at, image, product):
                    Path(product).write_bytes(b"bundle")
                    return dict(record=dict(included=[1] if included else [], dropped=[]))
                held = dict(next="assemble-promotion", rebuildInput=save_bytes(self.storage, json.dumps(packet).encode()),
                            promotionDrops=[dict(pr=9)])
                _, done = self.step(held, assemble=assemble)
                self.assertEqual(done["next"], expected)
                self.assertEqual(done["bundle"], pr.file_digest(self.storage / done["bundle"]))
                saved = json.loads(read_plan(self.storage, done["assembly"]))
                self.assertEqual(saved["record"]["dropped"], [dict(pr=9)])
                undropped = dict(held, promotionDrops=[])
                _, done = self.step(undropped, assemble=assemble)
                self.assertEqual(json.loads(read_plan(self.storage, done["assembly"]))["record"]["dropped"], [])

    def test_the_isolate_step_maps_build_failure_routes_and_the_report_step_records_its_receipt(self):
        for found, expected in (("assemble-train", "refresh-train-assembly"),
                                ("identify-build-failure", "isolate-promotion-build"), ("other", "other")):
            with self.subTest(found=found):
                _, result = self.step(dict(next="isolate-promotion-build"), isolate=Mock(return_value=dict(next=found)))
                self.assertEqual(result["next"], expected)
        _, empty = self.step(dict(next="report-empty-promotion"), empty=Mock(return_value="receipt"))
        self.assertEqual((empty["next"], empty["emptyEvidence"]), ("empty-promotion", "receipt"))

    def test_the_publish_step_refuses_a_rebuilt_pull_request_that_differs_from_its_publication(self):
        packet = save_bytes(self.storage, json.dumps(dict(prs=[])).encode())
        publish = Mock(return_value=dict(head="n" * 40))
        landed = dict(branch="train/x", train=dict(self.train, head="n" * 40, merge=None))
        observed, published = self.step(dict(next="publish-promotion-build", rebuildInput=packet), publish=publish,
                                        observe=Mock(return_value=landed))
        self.assertEqual((published["next"], published["publication"]["promotion"]), ("read-promotion-metadata", True))
        self.assertIs(observed, landed)
        for name, change in (("branch", dict(branch="other")), ("merged", dict(train=dict(landed["train"], merge="x"))),
                             ("head", dict(train=dict(landed["train"], head="z" * 40))), ("gone", dict(train=None))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "rebuilt promotion PR differs"):
                self.step(dict(next="publish-promotion-build", rebuildInput=packet), publish=publish,
                          observe=Mock(return_value=dict(landed, **change)))

    def test_the_metadata_step_refuses_hosted_refs_that_moved_while_it_published(self):
        stable = dict(branch="train/x", train=dict(self.train))
        _, meta = self.step(dict(next="read-promotion-metadata", publication={}), metadata=Mock(return_value="d" * 64),
                            observe=Mock(return_value=stable))
        self.assertEqual(meta, dict(next="reload-rebuilt-record", metadata="d" * 64))
        for bad in (None, dict(stable["train"], head="f" * 40)):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "refs changed while publishing"):
                self.step(dict(next="read-promotion-metadata", publication={}), metadata=Mock(return_value="d" * 64),
                          observe=Mock(return_value=dict(stable, train=bad)))

    def test_the_drop_step_hands_its_entries_back_to_a_fresh_assembly(self):
        entries = [dict(pr=5, head="5" * 40)]
        drop = Mock(return_value=(entries, "log-digest"))
        original = dict(included=[], train="train/x")
        record = Mock(return_value=original)
        for step in ("drop-principal-findings", "drop-matrix-failure", "drop-failed-member-checks"):
            with self.subTest(step):
                _, result = self.step(dict(next=step, promotionDrops=[dict(pr=4)]), drop=drop, record=record)
                self.assertEqual((result["next"], result["promotionDrops"], result["dropReceipt"]),
                                 ("refresh-train-assembly", [dict(pr=4), *entries], "log-digest"))
        self.assertEqual(drop.call_args.args[:3], (self.binding, original, self.train))
        self.assertEqual(drop.call_args.args[5], "2026-12-01T10:00:00+00:00")
        _, first = self.step(dict(next="drop-matrix-failure"), drop=drop, record=record)
        self.assertEqual(first["promotionDrops"], entries)


class PublishDropsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        self.train = dict(pr=7, head=HEAD, base=BASE)
        self.record = dict(train="train/x", base=BASE, head=HEAD, included=[dict(pr=5, head=MEMBER, issue=50)])
        failed = dict(pr=5, issue=50, head=MEMBER, message="check lint failed")
        self.candidate = dict(next="drop-failed-member-checks", failedMembers={"5": failed})
        self.receipt = dict(exit=0, pushed=False, pr=None, problems=[],
                            dropped=[dict(pr=5, issue=50, reason="not-ready", result="commented")])

    def publish(self, *, remote=None, receipt=None, code=0, candidate=None):
        remote = remote if remote is not None else f"{MEMBER}\trefs/pull/5/head"
        receipt = receipt if receipt is not None else self.receipt
        checkout = Mock()
        checkout.return_value.__enter__ = Mock(return_value=dict(root="/trusted"))
        checkout.return_value.__exit__ = Mock(return_value=False)
        reply = subprocess.CompletedProcess([], code, json.dumps(receipt).encode(), b"err")
        with patch.object(pr, "review_checkout", checkout), patch.object(pr, "git", return_value=remote) as git, \
                patch.object(pr.subprocess, "run", return_value=reply) as run:
            result = pr.publish_drops(dict(root="/r"), self.record, self.train, candidate or self.candidate,
                                      self.storage, "2026-12-01T10:00:00+00:00", 11)
        self.git, self.run = git, run
        return result

    def test_each_dropped_member_is_commented_once_and_read_back_before_it_is_recorded(self):
        entries, log = self.publish()
        self.assertEqual([(e["pr"], e["head"], e["reason"]) for e in entries], [(5, MEMBER, "not-ready")])
        self.assertIn(b"err", read_plan(self.storage, log))
        self.assertEqual(self.git.call_args.args[1:5], ("ls-remote", "--refs", "origin", "refs/pull/5/head"))
        argv = self.run.call_args.args[0]
        self.assertIn("--empty-drops-only", argv)
        self.assertEqual(self.run.call_args.kwargs["pass_fds"], (11,))
        sent = json.loads(read_plan(self.storage, entries[0]["run"]))
        self.assertIn("dropped PR #5", sent["5"]["message"])

    def test_a_moved_head_a_failed_writer_or_a_mismatched_readback_stops_the_drop(self):
        wrong = dict(self.receipt, dropped=[dict(pr=5, issue=51, reason="not-ready", result="commented")])
        cases = (("head moved", dict(remote=f"{'0' * 40}\trefs/pull/5/head"), "head changed before promotion drop"),
                 ("exit", dict(code=3), r"incomplete \(exit 3"),
                 ("issue", dict(receipt=wrong), "readback does not match"),
                 ("pushed", dict(receipt=dict(self.receipt, pushed=True)), "readback does not match"),
                 ("extra", dict(receipt=dict(self.receipt, dropped=self.receipt["dropped"] * 2)), "readback does not match"))
        for name, kwargs, text in cases:
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                self.publish(**kwargs)
        other = dict(self.candidate, failedMembers={"5": dict(self.candidate["failedMembers"]["5"], head="a" * 40)})
        with self.assertRaisesRegex(Refused, "belongs to another member"):
            self.publish(candidate=other)

    def test_a_matrix_or_principal_drop_that_does_not_match_its_measured_evidence_is_refused(self):
        def stored(value):
            return save_bytes(self.storage, json.dumps(value).encode())
        report = save_bytes(self.storage, b"Matrix\n## schema\n- Head: " + MEMBER.encode() + b"\n- Command: x\n- Output: o\n")
        failing = dict(pr=7, base=BASE, head=MEMBER, rows={"schema": "FAIL"}, files={"evidence.md": report, "o": report})
        drop = dict(pr=5, issue=50, head=MEMBER, test="t", row="schema", failing=stored(failing))
        matrix = lambda **changes: dict(next="drop-matrix-failure", matrixDrop=dict(drop, **changes))
        security = lambda **changes: dict(dropped=True, findings=[dict(level="R3", summary="bad")], **changes)
        def principal(rows, drops):
            return dict(next="drop-principal-findings", principalReport=dict(metadata=stored(dict(prs=rows)), drops=drops))
        cases = (("matrix other head", matrix(head="a" * 40), "different included PR"),
                 ("matrix other issue", matrix(issue=51), "different included PR"),
                 ("matrix passing row", matrix(failing=stored(dict(failing, rows={"schema": "PASS"}))), "measured failing evidence"),
                 ("matrix other train", matrix(failing=stored(dict(failing, pr=8))), "measured failing evidence"),
                 ("principal kept", principal([dict(pr=5, head=MEMBER, security=dict(security(), dropped=False))], [5]),
                  "does not match its included PR"),
                 ("principal other head", principal([dict(pr=5, head="a" * 40, security=security())], [5]),
                  "does not match its included PR"),
                 ("principal unlisted", principal([dict(pr=6, head=MEMBER, security=security())], [5]), "missing measured principal drop"),
                 ("principal none", principal([], []), "missing measured principal drop"))
        for name, candidate, text in cases:
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                self.publish(candidate=candidate)
