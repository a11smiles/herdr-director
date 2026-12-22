"""A description that only holds a local path is corrected by the process; any other fault still goes to its writer."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import body_repair, gate_findings
from kit.runtime.plans import save_bytes
from test_comment_rounds import BINDING, CommentRoundFixture, HEAD

REPORT = "## QA report\nChecked /tmp/qa-run.log by hand."
PATHS = ["the body holds a local path: /tmp/sql.json", "the body holds a local path: /tmp/sql.json`"]


class MendTests(unittest.TestCase):
    def test_paths_lose_their_directories_outside_the_report_and_the_report_stays_word_for_word(self):
        body = "Runs `/tmp/sql.json` and (see /Users/me/work/out.txt).\n" + REPORT + "\nEnd /private/var/x."
        self.assertEqual(body_repair.mend(body, REPORT),
                         "Runs `sql.json` and (see out.txt).\n" + REPORT + "\nEnd x.")

    def test_a_report_that_is_not_in_the_body_or_a_path_that_cannot_be_taken_off_is_left_alone(self):
        self.assertIsNone(body_repair.mend("no report here /tmp/a", REPORT))


class RepairRouteTests(CommentRoundFixture):
    def setUp(self):
        super().setUp()
        self.task.update(qaReceipt="qa1", bodyRepaired=[])
        self.state["actions"]["qa1"] = dict(id="qa1", assessment="qa-digest")
        self.qa = save_bytes(self.storage.with_suffix(".qa-evidence"), json.dumps(dict(report=REPORT)).encode())
        self.state["actions"]["qa1"]["assessment"] = self.qa
        self.written = []

    def route(self, problems=PATHS, body=None, head=HEAD):
        body = "Runs /tmp/sql.json now.\n" + REPORT if body is None else body
        pull = dict(state="open", body=body, head=dict(sha=head))
        with patch("kit.runtime.tracker.query", lambda args: pull), \
                patch("kit.runtime.task_publication.update_description", lambda b, pr, text: self.written.append((pr, text))):
            return gate_findings.route(BINDING, self.state, 1, self.storage,
                                       dict(failed=["delivery-check"], head=HEAD, problems=problems))

    def test_a_description_that_only_holds_local_paths_is_written_back_by_the_process_and_no_worker_is_sent(self):
        changes = self.route()
        self.assertEqual(changes, dict(bodyRepaired=[HEAD]))
        self.assertEqual(self.written, [(7, "Runs sql.json now.\n" + REPORT)])

    def test_the_same_head_is_corrected_once_then_goes_to_its_writer_as_before(self):
        self.task["bodyRepaired"] = [HEAD]
        self.assertEqual(self.route()["stage"], "completion")
        self.assertEqual(self.written, [])

    def test_other_description_faults_and_paths_inside_the_report_go_to_the_writer(self):
        self.assertEqual(self.route(problems=PATHS + ["the body has no Lane: x line"])["stage"], "completion")
        self.assertEqual(self.route(body=REPORT)["stage"], "completion")
        self.assertEqual(self.route(head="c" * 40)["stage"], "completion")
        self.assertEqual(self.written, [])


if __name__ == "__main__":
    unittest.main()
