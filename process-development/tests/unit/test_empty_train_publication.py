from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import assembly_publish
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes


class EmptyTrainPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.storage = Path(temporary.name)
        self.base = "a" * 40
        self.head = "b" * 40
        self.drop = dict(pr=17, head=self.head, reason="conflict", run="current")
        self.result = dict(exit=0, pushed=False, pr=None, problems=[],
                           dropped=[dict(pr=17, reason="conflict", issue=23, result="commented")])

    def publish(self, drops):
        record = dict(base=self.base, head=self.head, included=[], dropped=drops)
        receipt = save_bytes(self.storage, canonical(dict(run="current", record=record)))
        return assembly_publish.publish_empty({"root": str(self.storage)}, {"assembly": receipt},
                                              self.storage, "2026-12-09T17:00:00Z", 12)

    def writer(self, result):
        checkout = nullcontext({"root": str(self.storage)})
        for name, value in (("review_checkout", checkout), ("git", self.head + "\trefs/pull/17/head")):
            self.enter_patch(name, value)
        return self.enter_patch("subprocess.run", subprocess.CompletedProcess([], 0, json.dumps(result), ""))

    def enter_patch(self, name, result):
        stub = patch("kit.runtime.assembly_publish." + name, return_value=result)
        self.addCleanup(stub.stop)
        return stub.start()

    def test_empty_train_with_no_current_rejection_leaves_the_remote_alone(self):
        old = dict(self.drop, run="earlier")
        with patch.object(assembly_publish, "review_checkout") as checkout:
            recorded = json.loads(read_plan(self.storage, self.publish([old])))
        checkout.assert_not_called()
        self.assertEqual((recorded["head"], recorded["included"], recorded["dropped"]), (self.base, [], [old]))

    def test_current_rejection_is_published_through_the_empty_drops_writer(self):
        writer = self.writer(self.result)
        recorded = json.loads(read_plan(self.storage, self.publish([self.drop])))
        self.assertIn("--empty-drops-only", writer.call_args.args[0])
        self.assertEqual(recorded["result"], self.result)
        self.assertEqual(recorded["record"]["head"], self.base)

    def test_an_unexpected_push_is_refused_even_if_the_writer_reported_success(self):
        self.writer(dict(self.result, pushed=True))
        with self.assertRaisesRegex(Refused, "unexpected empty train publication"):
            self.publish([self.drop])
