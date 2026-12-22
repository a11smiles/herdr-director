"""A plan is drafted and reviewed on the default branch's present head, not on the commit the Task was admitted on."""
import io
import unittest

from kit.runtime import fresh_source
from kit.runtime.dispatch import Refused

OLD, NEW = "a" * 40, "b" * 40
REF = "refs/heads/main"
CFG = dict(worktree="/w", remote="origin")


def state(**task):
    return dict(tasks={"5": dict(launchAdmission=dict(source=dict(ref=REF, revision=OLD)), **task)})


class FreshSourceTests(unittest.TestCase):
    def current(self, stage="refinement", task=None, head=NEW, contained=True, fail=False, plain=None):
        out, made = io.StringIO(), []
        def read(root, *args):
            if fail:
                raise Refused("remote down")
            return f"{head}\t{REF}"
        def materialize(cfg, source):
            made.append(source)
            return dict(repository="/cache", revision=source["revision"])
        fresh_source._said.clear()
        got = fresh_source.current(CFG, state(**(task or {})), 5, plain or dict(repository="/old", revision=OLD), stage,
                                   read=read, materialize=materialize, contains=lambda *a: contained, out=out)
        return got, out.getvalue(), made

    def test_a_drafting_stage_starts_on_the_default_branch_head_that_contains_the_admitted_commit_and_says_so_once(self):
        for stage in ("refinement", "plan"):
            got, said, made = self.current(stage)
            self.assertEqual((got["revision"], len(made), said.count("checkout brought up from")), (NEW, 1, 1))
            self.assertIn(OLD[:12] + " to main " + NEW[:12], said)

    def test_nothing_changes_for_other_stages_a_delivered_head_a_head_that_did_not_move_or_one_that_does_not_contain_it(self):
        old = dict(repository="/old", revision=OLD)
        for case in (dict(stage="development"), dict(task=dict(artifact="x")), dict(head=OLD), dict(contained=False),
                     dict(plain=dict(repository="/r", revision="c" * 40))):
            with self.subTest(case):
                got = self.current(**case)[0]
                self.assertEqual(got, case.get("plain") or old)

    def test_a_remote_that_cannot_be_read_leaves_the_admitted_base_and_never_stops_the_dispatch(self):
        got, said, _ = self.current(fail=True)
        self.assertEqual(got["revision"], OLD)
        self.assertIn("starts on its admitted base", said)


if __name__ == "__main__":
    unittest.main()
