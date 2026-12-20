"""A Task whose change is another issue's written criterion has that criterion written by the process before its
reviews judge the head, and a ruling that names a step no role performs is a gap in the process, never the owner's."""
import unittest
from unittest.mock import patch

from kit.runtime import convergence, owner_stop, tracker_mirror
from kit.runtime.dispatch import Refused, new_state
from test_convergence import gone_to_governor, ruled
from test_effects import MemoryStore
from test_owner_stop import delivered, turn

FILE = "backlog/F01-x/F01-R01-T01.md"
SOURCE = ("---\nid: F01-R01-T01\ntype: Task\n---\n\n### Outcome\n\nShow it.\n\n### Acceptance criteria\n\n"
          "- [ ] 1. Given a list, then the new words say it.\n- [ ] 2. A second one.\n\n### Area\n\nx\n")
LIVE = ("### Outcome\n\nShow it.\n\n### Acceptance criteria\n\n- [ ] 1. Old words.\n\nThe developer does not tick.\n\n"
        "### Area\n\nx\n")
CRITERION = "Given Task #123 (F01-R01-T01), when its issue is read beside `backlog/`, then its criterion says the new words."


def task_with_head(state):
    task = delivered(state)
    task.update(criteria=[CRITERION], resources=dict(files=["src.yml", FILE]))
    return task


class TrackerMirrorTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("o/r")
        self.state["epoch"] = 1
        self.task = task_with_head(self.state)
        self.head = self.state["actions"][self.task["artifact"]]["head"]

    def test_the_issue_and_file_are_named_by_the_criterion_beside_the_files_of_the_change(self):
        self.assertEqual(tracker_mirror.target(self.task), (123, "F01-R01-T01", FILE))
        self.assertIsNone(tracker_mirror.target(dict(self.task, resources=dict(files=["src.yml"]))))
        self.assertIsNone(tracker_mirror.target(dict(self.task, criteria=["Given #123, then it works."])))

    def test_the_criterion_is_owed_once_per_head_and_holds_the_review_dispatch(self):
        self.assertEqual(tracker_mirror.owed(self.state, 31, self.task), (123, "F01-R01-T01", FILE, self.head))
        self.task["stage"] = "qa"
        self.assertRegex(tracker_mirror.hold(self.state, 31, self.task, "qa"), "issue #123 does not yet read as the criterion")
        self.assertIsNone(tracker_mirror.hold(self.state, 31, self.task, "development"))
        self.task["trackerMirror"] = dict(issue=123, head=self.head, at=5, changed=True)
        self.assertIsNone(tracker_mirror.owed(self.state, 31, self.task))
        self.task["trackerMirror"]["head"] = "b" * 40
        self.assertIsNotNone(tracker_mirror.owed(self.state, 31, self.task))

    def test_only_the_criterion_lines_of_the_issue_are_replaced(self):
        after = tracker_mirror.mirrored(LIVE, tracker_mirror.source_criteria(SOURCE, "F01-R01-T01"))
        self.assertEqual(after, LIVE.replace("- [ ] 1. Old words.\n", "- [ ] 1. Given a list, then the new words say it.\n"
                                             "- [ ] 2. A second one.\n"))
        with self.assertRaisesRegex(Refused, "does not carry the id"):
            tracker_mirror.source_criteria(SOURCE, "F01-R01-T02")
        with self.assertRaisesRegex(Refused, "QA evidence"):
            tracker_mirror.mirrored(LIVE.replace("[ ] 1", "[x] 1"), ["A."])

    def mirror(self, live=LIVE, source=SOURCE):
        store = MemoryStore()
        store.state = self.state
        self.state["owner"] = dict(machine="m")
        self.state["project"] = "o/r"
        body = dict(text=live)
        writes = []

        def read(args):
            return dict(number=123, state="open", body=body["text"])

        def write(binding, number, text, head, fence):
            fence()
            writes.append((number, text))
            body["text"] = text
        with patch("kit.runtime.task_links.requirement_lock"):
            changed = tracker_mirror.mirror(dict(machine="m", witness="w"), store, dict(slug="o/r"), 31, lambda: True, read=read,
                                            write=write, fetch=lambda *a: source, head=lambda binding: "c" * 40)
        return changed, writes, store

    def test_the_process_writes_the_criterion_once_and_records_it_for_the_head(self):
        changed, writes, store = self.mirror()
        self.assertEqual((changed, [n for n, _ in writes]), (True, [123]))
        self.assertEqual(store.state["tasks"]["31"]["trackerMirror"]["head"], self.head)
        self.assertTrue(store.state["tasks"]["31"]["trackerMirror"]["changed"])
        self.state = store.state
        self.assertEqual(self.mirror()[0:2], (False, []))

    def test_an_issue_that_already_reads_as_the_file_is_recorded_without_a_write(self):
        after = tracker_mirror.mirrored(LIVE, tracker_mirror.source_criteria(SOURCE, "F01-R01-T01"))
        changed, writes, store = self.mirror(live=after)
        self.assertEqual((changed, writes, store.state["tasks"]["31"]["trackerMirror"]["changed"]), (False, [], False))

    def test_reviews_that_read_the_old_words_are_credited_and_their_park_is_undone(self):
        self.task["stage"] = "qa"
        review = turn(self.state, "qa", "referred-to-owner")
        review.update(inputHead=self.head, settledAt=10)
        self.task.update(stage="owner-decision", ownerDecision=dict(
            stage="qa", resume="qa", receipt="a" * 64, asked=review["id"], ask=True, noticed=True, question="q"))
        cfg = dict(project="o/r", checkoutRoot="/nonexistent")
        self.assertEqual(owner_stop.unsupplied_rounds(cfg, self.state, 31, self.task), [])
        self.task["trackerMirror"] = dict(issue=123, head=self.head, at=20, changed=True)
        self.assertEqual(owner_stop.unsupplied_rounds(cfg, self.state, 31, self.task), [review["id"]])
        review["settledAt"] = 30
        self.assertEqual(owner_stop.unsupplied_rounds(cfg, self.state, 31, self.task), [])

    def test_a_sweep_says_a_refusal_and_goes_on(self):
        self.state["owner"] = dict(machine="m")
        store = MemoryStore()
        store.state = self.state
        channel = type("C", (), dict(enabled=lambda s: True, store=store, cfg=dict(worktree="w")))()
        tracker_mirror.LAST.clear()

        def refuse(*args):
            raise Refused("nope")
        self.assertEqual(tracker_mirror.sweep(channel, binding=dict(slug="o/r"), run=refuse, clock=lambda: 1000), [])
        self.assertEqual(tracker_mirror.sweep(channel, binding=dict(slug="o/r"), run=refuse, clock=lambda: 1010), [])
        self.assertEqual(tracker_mirror.sweep(channel, binding=dict(slug="o/r"), run=lambda *a: True, clock=lambda: 1100), [31])


class DeliveredSourceTests(unittest.TestCase):
    def test_the_file_is_read_from_the_verified_source_of_an_unpublished_head_never_the_remote(self):
        import subprocess, tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        repo = folder.name + "/verified.git"
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        work = folder.name + "/w"
        subprocess.run(["git", "clone", "-q", repo, work], check=True)
        (__import__("pathlib").Path(work) / "f.md").write_text(SOURCE)
        subprocess.run(["git", "-C", work, "add", "f.md"], check=True)
        subprocess.run(["git", "-C", work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "y"], check=True)
        revision = subprocess.run(["git", "-C", work, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", work, "push", "-q", "origin", "HEAD:refs/heads/side"], check=True)
        with patch("kit.runtime.worker_receipts.source_for", return_value=dict(repository=repo, revision=revision)):
            text = tracker_mirror.show(dict(root="/nonexistent"), "d" * 40, "f.md", cfg={}, state={}, issue=31)
        self.assertEqual(text, SOURCE.strip())


class UnperformableStepTests(unittest.TestCase):
    def test_the_names_no_role_performs_are_found(self):
        self.assertEqual(convergence.unperformable("The architect routes OP-TRACKER, then OP-TRACKER and OP-SYNC-2."),
                         ["OP-TRACKER", "OP-SYNC-2"])
        self.assertEqual(convergence.unperformable("Write the body with edit-issue.sh."), [])

    def test_a_grant_that_rests_on_such_a_step_is_held_for_repair_and_never_asks_the_owner(self):
        cfg, store, _ = ruled(self, gone_to_governor(), convergence.GRANT_TURNS,
                              closure="The architect routes OP-TRACKER to the business analyst.")
        task = store.state["tasks"]["7"]
        row = task["governorRulings"][0]
        self.assertEqual((row.get("choice"), row["unperformable"], "governorBinding" in task),
                         (None, ["OP-TRACKER"], False))
        self.assertEqual((task["stage"], task["ownerDecision"]["ask"], task["ownerDecision"]["defect"]),
                         ("owner-decision", False, True))


if __name__ == "__main__":
    unittest.main()
