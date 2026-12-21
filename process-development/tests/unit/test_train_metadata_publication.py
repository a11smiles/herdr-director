"""train_metadata and check_publication_refs: hosted metadata is recomputed, written when stale and read back."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import assembly_publish as ap
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes

BASE, HEAD, PR_HEAD = "b" * 40, "h" * 40, "p" * 40
BRANCH = "train/x"


from launched import past_interpreter  # noqa: E402


def block(name, value):
    return "<!-- %s\n%s\n-->" % (name, json.dumps(value, indent=2))


class TrainMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        self.record = dict(train=BRANCH, base=BASE, head=HEAD, included=[dict(pr=5, head=PR_HEAD)], dropped=[], runs=[])
        self.published = dict(record=save_bytes(self.storage, canonical(self.record)), pr=9, branch=BRANCH, head=HEAD)
        self.binding = dict(slug="o/r", branch="main")
        self.expected = dict(train=BRANCH, prs=[dict(pr=5, head=PR_HEAD)])

    def body(self, meta, record=None):
        return "text\n" + block("train-record v1", record or self.record) + "\n" + block("train-metadata:", meta)

    def pull(self, body, draft=True, head=HEAD):
        return dict(number=9, state="open", draft=draft, body=body, head=dict(ref=BRANCH, sha=head, repo=dict(full_name="o/r")),
                    base=dict(ref="main", repo=dict(full_name="o/r")))

    def metadata(self, bodies, stdout=None, rc=0, findings=None, published=None):
        calls = []

        def run(args, **kw):
            calls.append([str(a) for a in args])
            out = json.dumps(stdout or self.expected) if "--json" in args else ""
            return subprocess.CompletedProcess(args, rc, out, "err")

        @contextmanager
        def checkout(binding):
            yield dict(root=str(self.storage))
        read = Mock(side_effect=[self.pull(b) for b in bodies])
        with patch.object(ap, "review_checkout", checkout):
            try:
                result = ap.train_metadata(self.binding, published or self.published, self.storage, 0, read=read, run=run,
                                           findings=findings)
            except Refused as error:
                result = error
        return result, calls

    def test_stale_hosted_metadata_is_rewritten_and_read_back_or_left_alone_when_current(self):
        stale = self.body(dict(old=True))
        current = self.body(self.expected)
        result, calls = self.metadata([stale, current])
        self.assertEqual(json.loads(read_text(self.storage, result)), self.expected)
        self.assertEqual([c[-1] for c in calls], ["--json", "--write"])
        self.assertIn("--notes-only", calls[0])
        result, calls = self.metadata([current, current])
        self.assertEqual([c[-1] for c in calls], ["--json"])
        # security findings are passed by file and an exit 4 from the checker is tolerated with them
        result, calls = self.metadata([current, current], findings=[dict(f=1)], rc=4)
        self.assertIn("--security-findings", calls[0])
        self.assertNotIsInstance(result, Refused)

    def test_metadata_that_disagrees_with_the_record_or_the_hosted_body_is_refused(self):
        current = self.body(self.expected)
        cases = {
            "tool failed": (dict(bodies=[current], rc=3), "train metadata incomplete"),
            "different heads": (dict(bodies=[current], stdout=dict(self.expected, prs=[dict(pr=5, head="z" * 40)])), "different PRs"),
            "record changed": (dict(bodies=[self.body(self.expected, dict(self.record, base="c" * 40))]), "record changed"),
            "not read back": (dict(bodies=[self.body(dict(old=1)), self.body(dict(old=1))]), "differs from the verified notes"),
        }
        for name, (kw, text) in cases.items():
            with self.subTest(name):
                result, _ = self.metadata(**kw)
                self.assertIsInstance(result, Refused)
                self.assertRegex(str(result), text)

    def test_publication_refs_must_match_the_assembled_record(self):
        record = dict(self.record, included=[dict(pr=5, head=PR_HEAD)])
        assembly = dict(refs={"refs/heads/" + BRANCH: HEAD})
        lines = {"refs/heads/main": BASE, "refs/heads/" + BRANCH: HEAD, "refs/pull/5/head": PR_HEAD}

        def listing(**override):
            merged = dict(lines, **override)
            return "\n".join(f"{sha}\t{ref}" for ref, sha in merged.items())
        with patch.object(ap, "git", return_value=listing()):
            ap.check_publication_refs(dict(binding_root=1, root="/r", branch="main"), assembly, record)
        for change in ({"refs/heads/main": "0" * 40}, {"refs/pull/5/head": "0" * 40}, {"refs/heads/" + BRANCH: "0" * 40}):
            with self.subTest(change), patch.object(ap, "git", return_value=listing(**change)):
                with self.assertRaisesRegex(Refused, "refs changed"):
                    ap.check_publication_refs(dict(root="/r", branch="main"), assembly, record)


def read_text(storage, digest):
    from kit.runtime.plans import read_plan
    return read_plan(storage, digest).decode()


class PublishBuildTests(unittest.TestCase):
    slot = "o/r/train-build/2026-01-01T00:00:00Z"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        self.record = dict(train=BRANCH, base=BASE, head=HEAD, included=[dict(pr=5, head=PR_HEAD)], dropped=[], runs=[])
        self.assembly = dict(record=self.record, run="run1", refs={})
        build = dict(passed=True, base=BASE, head=HEAD, checks=[dict(command=["make"], exit=0, seconds=1, log="l")])
        bundle = self.storage / "bundle"
        bundle.write_bytes(b"bundle")
        digest = ap.file_digest(bundle)
        bundle.rename(self.storage / digest)
        self.saved = dict(assembly=save_bytes(self.storage, canonical(self.assembly)),
                          build=save_bytes(self.storage, canonical(build)), bundle=digest)
        self.binding = dict(slug="o/r", branch="main", root="/r")
        self.packet = dict(branch=BRANCH, prior=None, prs=[dict(pr=5, head=PR_HEAD)])
        self.expected = ap.build_record(self.assembly, build, "2026-01-01T00:00:00Z")
        self.writer = dict(pr="PR #9 draft description written", exit=0, head=HEAD, train=BRANCH, problems=[], dropped=[])
        self.hosted = dict(self.expected)
        self.base_head, self.ancestor, self.calls = BASE, 0, []

    def publish(self, *, packet=None, saved=None, writer=None, hosted=None, writer_rc=0, draft=None, assembly_refs=None,
                promotion=False, lines=None):
        @contextmanager
        def checkout(binding):
            yield dict(root=str(self.storage))

        def git(root, *args):
            self.calls.append(args)
            if args[0] == "rev-parse":
                return self.base_head
            if args[0] == "ls-remote":
                return lines if lines is not None else "\n".join(
                    [f"{BASE}\trefs/heads/main", f"{HEAD}\trefs/heads/{BRANCH}", f"{PR_HEAD}\trefs/pull/5/head"])
            return ""

        def run(argv, **kw):
            argv = [str(a) for a in past_interpreter(argv)]
            self.calls.append(tuple(argv))
            if argv[0] == "git":
                return subprocess.CompletedProcess(argv, self.ancestor, b"", b"")
            if argv[0].endswith("train-record"):
                return subprocess.CompletedProcess(argv, 0, json.dumps(self.hosted if hosted is None else hosted), "")
            return subprocess.CompletedProcess(argv, writer_rc, json.dumps(writer or self.writer), "")
        if assembly_refs is not None:
            data = dict(self.assembly, refs=assembly_refs)
            saved = dict(self.saved, assembly=save_bytes(self.storage, canonical(data)))
        pull = dict(number=9, state="open", draft=draft if draft is not None else True, body="x",
                    head=dict(ref=BRANCH, sha=HEAD, repo=dict(full_name="o/r")),
                    base=dict(ref="main", repo=dict(full_name="o/r")))
        with patch.object(ap, "review_checkout", checkout), patch.object(ap, "git", git), patch.object(ap.subprocess, "run", run):
            try:
                return ap.publish_build(self.binding, packet or self.packet, self.storage, saved or self.saved, self.slot, 0,
                                        read=Mock(return_value=pull))
            except Refused as error:
                return error

    def test_a_verified_build_is_published_as_a_draft_and_read_back_from_the_hosted_record(self):
        result = self.publish()
        self.assertEqual((result["pr"], result["branch"], result["head"]), (9, BRANCH, HEAD))
        publish_call = [c for c in self.calls if c and str(c[0]).endswith("train-publish")][0]
        self.assertNotIn("--rebuilt-from", publish_call)
        # a rebuild that does not descend from the earlier train replaces only the captured ref
        old = "d" * 40
        self.calls.clear()
        self.ancestor = 1
        self.publish(assembly_refs={"refs/heads/" + BRANCH: old})
        self.assertIn("--rebuilt-from", [c for c in self.calls if c and str(c[0]).endswith("train-publish")][0])
        self.ancestor = 2
        error = self.publish(assembly_refs={"refs/heads/" + BRANCH: old})
        self.assertRegex(str(error), "previous train ancestry")

    def test_publication_is_refused_when_the_inventory_bundle_or_default_branch_moved(self):
        self.assertRegex(str(self.publish(packet=dict(self.packet, branch="other"))), "different slot")
        self.assertRegex(str(self.publish(packet=dict(self.packet, prior=dict(draft=False), prs=self.packet["prs"]))), "under promotion")
        self.assertRegex(str(self.publish(packet=dict(self.packet, prs=[]))), "left the Ready inventory")
        self.base_head = "0" * 40
        self.assertRegex(str(self.publish()), "default branch advanced")
        self.base_head = BASE
        (self.storage / self.saved["bundle"]).write_bytes(b"tampered")
        self.assertRegex(str(self.publish()), "bundle changed")

    def test_writer_and_hosted_record_disagreements_and_promotion_identity_are_refused(self):
        cases = {
            "writer exit": (dict(writer_rc=1), "draft publication pending"),
            "unconfirmed": (dict(writer=dict(self.writer, pr="PR #9 ready description written")), "did not confirm"),
            "wrong head": (dict(writer=dict(self.writer, head="0" * 40)), "did not confirm"),
            "hosted differs": (dict(hosted=dict(self.expected, head="0" * 40)), "does not match the verified build"),
            "changed refs": (dict(lines=f"{BASE}\trefs/heads/main"), "refs changed"),
        }
        for name, (kw, text) in cases.items():
            with self.subTest(name):
                self.assertRegex(str(self.publish(**kw)), text)
        # a promotion rebuild must keep the train PR identity and its recorded description
        promoted = dict(self.packet, prior=dict(draft=True, body="x"), promotion=dict(pr=9, head=HEAD))
        self.slot = "o/r/train-promotion/2026-01-01T00:00:00Z"
        self.assertEqual(self.publish(packet=promoted, draft=False)["pr"], 9)
        self.assertRegex(str(self.publish(packet=dict(promoted, promotion=dict(pr=8, head=HEAD)), draft=False)),
                         "PR identity|different slot|does not reference")
        self.assertRegex(str(self.publish(packet=dict(promoted, prior=dict(draft=True, body="old")), draft=False)),
                         "description changed")
