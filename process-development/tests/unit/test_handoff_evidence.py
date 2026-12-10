"""Which project evidence a retirement handoff must carry, and the refusals when an archive or area is unsafe."""
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.handoff import (active_artifacts, active_sources, install_member, members, private_dir,
                                 regular, required_members, restore)

D = {name: chr(ord("a") + i) * 64 for i, name in enumerate("abcdefghijklmnopqrstuvwxyz")}


def a(n):
    return D[n]


def state(**fields):
    return dict(dict(actions={}, tasks={}), **fields)


class RequiredMembersTests(unittest.TestCase):
    def test_every_recorded_evidence_reference_names_the_area_the_successor_must_receive(self):
        actions = {
            "gr": dict(evidence="ge"), "gn": {},
            "n": dict(stage="native-review", evidence=a("a"), assessment=a("b"), nativeFacts=a("c"),
                      interruptedEvidence=a("d"), coachingSnapshots=dict(x=a("e"))),
            "n2": dict(stage="native-review", evidence=a("f")),
            "c": dict(stage="coaching", evidence=a("g"), feedback=a("h"), assessment=a("i")),
            "c2": dict(stage="coaching-qa", evidence=a("j")),
            "s": dict(stage="security", slot=1, evidence=a("k"), assessment=a("l"), patch=a("m")),
            "s2": dict(stage="security", evidence=a("n")),
            "p": dict(stage="plan", assessment=a("o"), finding=a("p"), plan=a("q")),
            "e": dict(existingPr=81, assessment=a("r")),
            "pr": dict(proofAssignment=True, assessment=a("s")),
            "q": dict(stage="question-sweep", evidence=a("t"), assessment=a("u")),
            "q2": dict(stage="question-sweep", evidence=a("v")),
            "r": dict(stage="requirement-review", evidence=a("w"), assessment=a("x")),
            "r2": dict(stage="iteration-conflict-review", evidence=a("y")),
            "b": dict(stage="backlog-filing", evidence=a("z")),
            "w": dict(stage="prior-work-review", evidence="1" * 64, assessment="2" * 64),
            "w2": dict(stage="prior-work-review", evidence="3" * 64),
        }
        found = required_members(state(
            actions=actions,
            directions={"d1": {}}, instructionConflicts={"d2": {}},
            nativeGovernorHistory={"i": ["h1", "h2"]}, nativeGovernorOutcomes={"i": "o1"},
            jobs={"j1": dict(job="coaching", evidence="e1", assessment="e2", securityRechecks=[dict(id="rc/1")]),
                  "j2": dict(job="review-repair", receipt="rr"), "j3": dict(job="review-repair"),
                  "j4": dict(job="other", evidence="ignored")},
            questions={"q1": dict(details="qd", state="open"), "q2": dict(details="qd2", state="answered", answer="qa")},
            productQuestions={"p1": dict(digest="pd")},
            governorCases={"g1": "gr", "g2": "gn"}, **dict(),
            incidentalFindings={"f1": dict(digest="fd", assessment="fa"), "f2": dict(digest="fd2")},
            scopeReconciliations={"s": dict(before="sb", after="sa")}))
        expected = {"directions/d1", "directions/d2", "native-governor/h1", "native-governor/h2", "native-governor/o1",
                    "coaching-evidence/e1", "coaching-evidence/e2", "coaching-evidence/rc", "repair-evidence/rr",
                    "alerts/qd", "alerts/qd2", "alerts/qa", "incidental-evidence/pd", "governor/g1",
                    "incidental-evidence/fd", "incidental-evidence/fa", "incidental-evidence/fd2",
                    "prior-work-evidence/sb", "prior-work-evidence/sa"}
        for area, letters in (("coaching-evidence", "eghij"), ("native-reviews", "abf"), ("native-governor", "c"),
                              ("interrupted-work", "d"), ("pr-evidence", "klm"), ("review-evidence", "os"),
                              ("plans", "q"), ("qa-evidence", "r"), ("question-evidence", "tuv"),
                              ("requirement-evidence", "wxy"), ("incidental-evidence", "z")):
            expected.update(area + "/" + a(letter) for letter in letters)
        expected.update("prior-work-evidence/" + digit * 64 for digit in "123")
        self.assertEqual(found, expected)

    def test_task_evidence_is_required_until_the_task_lands_and_interrupted_work_must_be_captured_first(self):
        actions = dict(qa=dict(assessment=a("a")), pr=dict(assessment=a("b"), metadataEvidence=a("c")),
                       live=dict(metadataEvidence=a("d")), gone=dict(), work=dict(interruptedEvidence=a("e")))
        task = dict(candidatePlan=a("f"), approvedPlan=a("g"), qaReceipt="qa", prReceipt="pr", active="live",
                    gateDecision=dict(digest=a("h")), metadataCorrection=dict(digest=a("i")))
        base = dict(actions=actions, tasks={"1": task, "2": dict(candidatePlan=a("z")), "3": dict(interruptedWorker="work")},
                    landedTasks={"2": {}}, migrationInventory={
                        "4": dict(evidence=a("j"), registration=dict(scope=a("k"))), "5": dict(evidence=a("l")),
                        "6": dict(evidence=a("m")), "7": {}}, stages={})
        base["landedTasks"]["6"] = {}
        found = required_members(base)
        self.assertEqual({m for m in found if "/" in m}, {
            "plans/" + a("f"), "plans/" + a("g"), "qa-evidence/" + a("a"), "pr-evidence/" + a("b"),
            "pr-evidence/" + a("c"), "pr-evidence/" + a("d"), "pr-evidence/" + a("h"), "pr-evidence/" + a("i"),
            "scope-evidence/" + a("j"), "scope-evidence/" + a("k"), "scope-evidence/" + a("l"),
            "interrupted-work/" + a("e")})
        base["actions"]["work"] = dict()
        with self.assertRaisesRegex(Refused, "capture the interrupted developer files"):
            required_members(base)


class EvidenceAreaTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_areas_files_and_active_results_are_trusted_only_when_private_regular_and_verified(self):
        shared = self.root / "shared"
        shared.mkdir(mode=0o755)
        shared.chmod(0o755)
        with self.assertRaisesRegex(Refused, "owner-private directory"):
            private_dir(shared)
        (self.root / "link").symlink_to(shared)
        with self.assertRaisesRegex(Refused, "owner-private directory"):
            private_dir(self.root / "link")
        self.assertEqual(private_dir(self.root / "new").stat().st_mode & 0o777, 0o700)
        (self.root / "plain").write_text("x")
        with regular(self.root / "plain") as stream:
            self.assertEqual(stream.read(), b"x")
        for bad in (self.root / "new", self.root / "link2"):
            if bad.name == "link2":
                bad.symlink_to(self.root / "plain")
            with self.subTest(bad.name), self.assertRaises((Refused, OSError)):
                with regular(bad):
                    pass
        cfg = dict(witness=str(self.root / "head"), governorEvidence=str(self.root / "gov"),
                   checkoutRoot=str(self.root / "workers"), project="o/r")
        plans = private_dir(self.root / "head.plans")
        (plans / ("f" * 64)).write_text("kept")
        (plans / "not-a-digest").write_text("ignored")
        self.assertEqual([m[0] for m in members(cfg, dict(actions={}))], ["plans/" + "f" * 64])
        with self.assertRaisesRegex(Refused, "invalid Governor case"):
            list(members(cfg, dict(governorCases=dict(bad="r"), actions=dict(r=dict(evidence="e")))))
        with self.assertRaisesRegex(Refused, "invalid finding"):
            list(members(cfg, dict(actions=dict(r=dict(finding="short")))))
        artifact = dict(id="a" * 64, issue=3, stage="development", status="settled", disposition="approved")
        base = dict(tasks={"3": dict(artifact="a" * 64)}, actions={"a" * 64: artifact})
        self.assertEqual(list(active_artifacts(base)), [artifact])
        self.assertEqual(list(active_artifacts(dict(base, landedTasks={"3": {}}))), [])
        for change in (dict(id="b" * 64), dict(issue=4), dict(stage="plan"), dict(status="reserved"),
                       dict(disposition="rejected")):
            with self.subTest(change), self.assertRaisesRegex(Refused, "verified developer result"):
                list(active_artifacts(dict(base, actions={"a" * 64: dict(artifact, **change)})))
        source = dict(ref="refs/heads/main", revision="c" * 40)
        tasks = {"1": dict(launchAdmission=dict(source=source)), "2": dict(source=source, artifact="a"),
                 "3": dict(source=dict(source, revision="d" * 40)), "4": {}}
        self.assertEqual(sorted(active_sources(dict(tasks=tasks, landedTasks={"3": {}}))), ["c" * 40])


class RestoreRefusalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = dict(project="o/r", machine="second", witness=str(self.root / "second"),
                        governorEvidence=str(self.root / "gov"), checkoutRoot=str(self.root / "workers"))
        self.payload = b"evidence"
        self.digest = hashlib.sha256(self.payload).hexdigest()

    def archive(self, entries=None, manifest=None, names=None, revision="r"):
        entries = {"plans/" + self.digest: self.payload} if entries is None else entries
        files = {name: hashlib.sha256(data).hexdigest() for name, data in entries.items()}
        manifest = dict(dict(project="o/r", successor="second", revision=revision, files=files, artifacts={},
                             sources={}), **(manifest or {}))
        path = self.root / "handoff.tar"
        with tarfile.open(path, "w") as tar:
            for name, data in [*entries.items(), ("manifest.json", json.dumps(manifest).encode())] + list(names or []):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path, dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest(), size=path.stat().st_size,
                          sourceRevision="r")

    def test_an_archive_is_installed_only_when_every_entry_is_known_digest_exact_and_complete(self):
        path, record = self.archive()
        restore(self.cfg, dict(actions={}), record, path)
        self.assertEqual((self.root / "second.plans" / self.digest).read_bytes(), self.payload)
        restore(self.cfg, dict(actions={}), record, path)
        blank = dict(actions={})
        refusals = (
            ("differs from the signed retirement", lambda: restore(self.cfg, blank, dict(record, size=1), path)),
            ("differs from the signed retirement", lambda: restore(self.cfg, blank, dict(record, sha256="0" * 64), path)),
            ("invalid or duplicate", lambda: self.restore_archive(names=[("plans/" + self.digest, b"x")])),
            ("invalid or duplicate", lambda: self.restore_archive(names=[("../escape", b"x")])),
            ("invalid or duplicate", lambda: self.restore_archive(names=[("/abs", b"x")])),
            ("does not belong", lambda: self.restore_archive(manifest=dict(project="other"))),
            ("does not belong", lambda: self.restore_archive(manifest=dict(successor="third"))),
            ("does not belong", lambda: self.restore_archive(manifest=dict(files={}))),
            ("missing an active developer artifact", lambda: self.restore_archive(manifest=dict(artifacts={"z": {}}))),
            ("missing a registered task source", lambda: self.restore_archive(manifest=dict(sources={"z": {}}))),
            ("invalid handoff evidence identity", lambda: self.restore_archive(entries={"plans/short": b"x"})),
            ("unrecognized project handoff entry", lambda: self.restore_archive(entries={"other/" + self.digest: b"x"})),
            ("unrecognized project handoff entry", lambda: self.restore_archive(
                entries={"plans/" + "9" * 64: b"x"}, manifest=dict(files={"plans/" + "9" * 64: self.digest}))),
        )
        for message, call in refusals:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                call()

    def restore_archive(self, **kwargs):
        path, record = self.archive(**kwargs)
        restore(self.cfg, dict(actions={}), record, path)

    def test_existing_or_corrupted_installs_never_replace_verified_evidence(self):
        target = self.root / "area" / self.digest
        install_member(target, io.BytesIO(self.payload), self.digest)
        install_member(target, io.BytesIO(b"ignored"), self.digest)
        self.assertEqual(target.read_bytes(), self.payload)
        with self.assertRaisesRegex(Refused, "conflicts with the signed project handoff"):
            install_member(target, io.BytesIO(self.payload), "0" * 64)
        fresh = self.root / "area" / ("f" * 64)
        with self.assertRaisesRegex(Refused, "failed its digest check"):
            install_member(fresh, io.BytesIO(b"tampered"), "f" * 64)
        self.assertFalse(fresh.exists())
        self.assertEqual(sorted(os.listdir(self.root / "area")), [self.digest])
