from unittest import TestCase
from unittest.mock import patch

from kit.runtime.assembly_publish import check_publication_refs
from kit.runtime.dispatch import Refused


class TrainPublicationRefsTests(TestCase):
    def setUp(self):
        self.record = dict(train="train/slot", head="b"*40, base="a"*40, included=[dict(pr=4, head="c"*40)])
        self.refs = {"refs/heads/main":self.record["base"], "refs/pull/4/head":"c"*40}

    def confirm(self):
        listing = "\n".join(f"{head}\t{ref}" for ref, head in self.refs.items())
        with patch("kit.runtime.assembly_publish.git", return_value=listing):
            check_publication_refs(dict(root="/fixture", branch="main"), dict(refs={}), self.record)

    def test_new_train_branch_can_be_published_without_manual_creation(self):
        self.confirm()

    def test_changed_member_head_invalidates_the_prepared_train(self):
        self.refs["refs/pull/4/head"] = "d"*40
        with self.assertRaises(Refused):
            self.confirm()

    def test_another_published_train_cannot_be_overwritten(self):
        self.refs["refs/heads/train/slot"] = "e"*40
        with self.assertRaises(Refused):
            self.confirm()
