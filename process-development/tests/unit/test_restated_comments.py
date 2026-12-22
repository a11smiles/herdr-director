"""A comment that restates an answered point on unchanged lines is answered by the process, never sent to a developer."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import gate_findings, restated_comments as rc
from kit.runtime.plans import save_bytes
from test_comment_rounds import BINDING, CommentRoundFixture, HEAD

OLD = "b" * 40
WHY = "not an issue - the criteria name no runner isolation"
HUNK = "@@ -10,3 +10,4 @@\n a\n b\n+c\n d\n"
BOT = "copilot-pull-request-reviewer"


def compare(files, status="ahead"):
    return lambda args: dict(status=status, files=files)


class PatchTests(unittest.TestCase):
    def test_a_line_is_unchanged_only_when_no_hunk_touches_it_and_nothing_before_it_shifted(self):
        self.assertTrue(rc.unchanged("@@ -1,2 +1,2 @@\n-x\n+y\n z\n", 39))
        self.assertFalse(rc.unchanged("@@ -1,2 +1,3 @@\n x\n+y\n z\n", 39))  # a line was added before it: it moved
        self.assertFalse(rc.unchanged("@@ -38,3 +38,3 @@\n a\n-b\n+c\n d\n", 39))  # the line itself
        self.assertTrue(rc.unchanged("@@ -30,3 +30,3 @@\n a\n-b\n+c\n d\n", 39))
        self.assertTrue(rc.unchanged("@@ -40,2 +40,2 @@\n a\n-b\n+c\n", 39))
        self.assertFalse(rc.unchanged(None, 39))


class RestatedRouteTests(CommentRoundFixture):
    def answered(self, answer=WHY):
        digest = save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=OLD, checks=[], numbered=True, threads=[
            dict(thread="T1", path="w.yml", line=39, body="Use fresh runners.", author=BOT, number=1)])).encode())
        self.turn("round1", gateEvidence=digest, head=OLD, answersOnly={"1": answer})

    def route(self, body="Use fresh runners.", author=BOT, files=(), status="ahead", closes=None, thread="T9"):
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[dict(thread=thread, path="w.yml", line=39)]))).encode())
        closed = [] if closes is None else closes
        with patch("kit.runtime.tracker.query", compare(list(files), status)), \
                patch("kit.runtime.stop_rulings.close_comment", lambda *a, **k: closed.append((a, k)) or True):
            return gate_findings.route(
                BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                comments=lambda binding, rows: [dict(thread=thread, path="w.yml", line=39, author=author, body=body)])

    def test_the_same_reviewer_on_unchanged_lines_is_answered_with_the_recorded_reason_and_no_turn_is_made(self):
        self.answered()
        closed = []
        self.assertEqual(self.route(closes=closed), {})
        self.assertEqual(len(closed), 1)
        args, kwargs = closed[0]
        self.assertEqual(args[1:4], (7, HEAD, "T9"))
        self.assertIn(WHY, kwargs["body"])
        self.assertIn(OLD[:12], kwargs["body"])

    def test_a_file_the_range_does_not_list_or_a_hunk_away_from_the_line_is_unchanged(self):
        self.answered()
        other = dict(filename="x.yml", status="modified", patch=HUNK)
        far = dict(filename="w.yml", status="modified", patch="@@ -100,1 +100,1 @@\n-a\n+b\n")
        for files in ([other], [other, far]):
            self.assertEqual(self.route(files=files), {})

    def test_the_process_own_security_finding_restates_whoever_answered_first(self):
        self.answered()
        self.assertEqual(self.route(body="[R3] The runner is shared.", author="a11smiles"), {})

    def test_everything_else_still_goes_to_the_developer(self):
        self.answered()
        touched = dict(filename="w.yml", status="modified", patch="@@ -38,3 +38,3 @@\n a\n-b\n+c\n d\n")
        cases = {
            "changed line": dict(files=[touched]),
            "renamed file": dict(files=[dict(filename="n.yml", previous_filename="w.yml", status="renamed")]),
            "no patch": dict(files=[dict(filename="w.yml", status="modified")]),
            "head not a descendant": dict(status="diverged"),
            "another reviewer": dict(author="someone"),
            "new evidence": dict(body="New evidence: the runner is shared."),
        }
        for name, extra in cases.items():
            with self.subTest(name):
                closed = []
                self.assertEqual(self.route(closes=closed, **extra)["stage"], "development")
                self.assertEqual(closed, [])

    def test_a_point_answered_with_a_correction_is_not_a_reason(self):
        self.answered("corrected - guarded")
        self.assertEqual(self.route()["stage"], "development")

    def test_the_answered_thread_itself_is_not_closed_by_its_own_answer(self):
        self.answered()
        self.assertEqual(self.route(thread="T1")["stage"], "development")

    def test_the_security_review_is_given_the_points_already_answered_with_a_reason(self):
        from kit.runtime import reviewer_launch
        self.answered()
        found = reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage)
        self.assertEqual([(row["path"], row["line"], row["head"], row["answer"]) for row in found], [("w.yml", 39, OLD[:12], WHY)])
        self.answered("corrected - guarded")  # the same turn, now answered with a correction: no reason to give
        self.assertEqual(reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage), [])


if __name__ == "__main__":
    unittest.main()
