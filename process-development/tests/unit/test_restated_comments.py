"""A comment that restates an answered point on unchanged lines is answered by the process, never sent to a developer."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import gate_findings, restated_comments as rc
from kit.runtime.plans import save_bytes
from test_comment_rounds import BINDING, CommentRoundFixture, HEAD

MEASURED = "d" * 40   # the head the answered comment was read on (its line number is at this head)
RESULT = "b" * 40     # the head the developer's answering commit made
WHY = "not an issue - the criteria name no runner isolation"
BOT = "copilot-pull-request-reviewer"
TEXT = "Use fresh runners."
# The shape GitHub's compare answers with (recorded from a read-only call: status, files[].filename/status/patch).
REAL = ("@@ -50,7 +50,7 @@ export class SqlFailureLog implements FailureLog {\n export class SqlUsers implements Users {\n"
        "   constructor(private readonly q: Query) {}\n   async byIdentifier(identifier: string) {\n"
        "-    const rows = await this.q<{ id: string }>(`old`)\n+    const rows = await this.q<{ id: string; role: RoleT }>(`new`)\n"
        "     return rows\n   }\n }\n")
ADD_TOP = "@@ -1,2 +1,7 @@\n+a\n+b\n+c\n+d\n+e\n x\n y\n"


def fake_compare(files, status="ahead", seen=None):
    def read(args):
        if seen is not None:
            seen.append(args[1])
        return dict(status=status, files=files)
    return read


class PatchTests(unittest.TestCase):
    def test_a_line_is_carried_through_a_patch_only_when_no_hunk_touches_it(self):
        self.assertEqual(rc.carried(REAL, 51), 51)
        self.assertIsNone(rc.carried(REAL, 53))  # the changed line
        self.assertEqual(rc.carried(REAL, 54), 54)
        self.assertEqual(rc.carried(REAL, 40), 40)  # before the hunk
        self.assertEqual(rc.carried(REAL, 80), 80)  # after a hunk that adds no lines
        self.assertEqual(rc.carried(ADD_TOP, 40), 45)  # five lines were added above it
        self.assertEqual(rc.carried("@@ -1,2 +1,2 @@\n-x\n+y\n z\n", 39), 39)
        self.assertIsNone(rc.carried(None, 39))


class RestatedRouteTests(CommentRoundFixture):
    def answered(self, answer=WHY, line=39, side="RIGHT", measured=MEASURED, text=TEXT, author=BOT):
        digest = save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=measured, checks=[], numbered=True, threads=[
            dict(thread="T1", path="w.yml", line=line, body=text, author=author, side=side, number=1)])).encode())
        self.turn("round1", gateEvidence=digest, head=RESULT, answersOnly={"1": answer})
        self.state["actions"]["round1"]["inputHead"] = measured

    def route(self, body=TEXT, author=BOT, files=(), status="ahead", closes=None, thread="T9", line=39, side="RIGHT",
              outdated=False, seen=None):
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[dict(thread=thread, path="w.yml", line=line)]))).encode())
        closed = [] if closes is None else closes
        with patch("kit.runtime.tracker.query", fake_compare(list(files), status, seen)), \
                patch("kit.runtime.stop_rulings.close_comment", lambda *a, **k: closed.append((a, k)) or True):
            return gate_findings.route(
                BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
                comments=lambda binding, rows: [dict(thread=thread, path="w.yml", line=line, author=author, body=body,
                                                     side=side, outdated=outdated)])

    def test_the_same_reviewer_saying_the_same_thing_on_unchanged_lines_gets_the_recorded_reason_and_no_turn_is_made(self):
        self.answered()
        closed, seen = [], []
        self.assertEqual(self.route(closes=closed, seen=seen), {})
        self.assertEqual(len(closed), 1)
        args, kwargs = closed[0]
        self.assertEqual(args[1:4], (7, HEAD, "T9"))
        self.assertIn(WHY, kwargs["body"])
        self.assertIn(RESULT[:12], kwargs["body"])
        # the range is read from the head the line number was measured on, with full commit ids
        self.assertEqual(seen, [f"repos/o/r/compare/{MEASURED}...{HEAD}"])

    def test_the_line_is_followed_through_the_developers_own_answering_commit_and_later_ones(self):
        self.answered(line=40)
        moved = dict(filename="w.yml", status="modified", patch=ADD_TOP)
        # five lines were added above: the comment now at 45 is the old line 40, the one now at 40 is other code
        closed = []
        self.assertEqual(self.route(files=[moved], line=45, closes=closed), {})
        self.assertEqual(len(closed), 1)
        closed = []
        self.assertEqual(self.route(files=[moved], line=40, closes=closed)["stage"], "development")
        self.assertEqual(closed, [])

    def test_a_file_the_range_does_not_list_or_a_hunk_away_from_the_line_is_unchanged(self):
        self.answered(line=99)
        other = dict(filename="x.yml", status="modified", patch=REAL)
        far = dict(filename="w.yml", status="modified", patch="@@ -300,1 +300,1 @@\n-a\n+b\n")
        for files in ([other], [other, far]):
            self.assertEqual(self.route(files=files, line=99), {})

    def test_everything_else_still_goes_to_the_developer(self):
        self.answered()
        touched = dict(filename="w.yml", status="modified", patch="@@ -38,3 +38,3 @@\n a\n-b\n+c\n d\n")
        cases = {
            "changed line": dict(files=[touched]),
            "renamed file": dict(files=[dict(filename="n.yml", previous_filename="w.yml", status="renamed")]),
            "no patch": dict(files=[dict(filename="w.yml", status="modified")]),
            "head not a descendant": dict(status="diverged"),
            "another reviewer": dict(author="someone"),
            "another point by the same reviewer": dict(body="A different problem on the same line."),
            "a security finding is not taken for the process's own on its text": dict(body="[R3] " + TEXT, author="someone"),
            "text that only claims to be a finding": dict(body="[R3] Something unrelated."),
            "a comment on a deleted line": dict(side="LEFT"),
            "an outdated thread": dict(outdated=True),
        }
        for name, extra in cases.items():
            with self.subTest(name):
                closed = []
                self.assertEqual(self.route(closes=closed, **extra)["stage"], "development")
                self.assertEqual(closed, [])

    def test_a_point_answered_on_a_deleted_line_is_not_a_reason(self):
        self.answered(side="LEFT")
        self.assertEqual(self.route()["stage"], "development")

    def test_a_point_answered_with_a_correction_is_not_a_reason(self):
        self.answered("corrected - guarded")
        self.assertEqual(self.route()["stage"], "development")

    def test_the_process_own_review_is_known_by_its_author_as_github_reports_it_and_its_unchanged_text(self):
        self.answered(author="a11smiles", text="[R3] The runner is shared.")
        self.assertEqual(self.route(body="[R3] The runner is shared.", author="a11smiles"), {})

    def test_the_answered_thread_itself_is_not_closed_by_its_own_answer(self):
        self.answered()
        self.assertEqual(self.route(thread="T1")["stage"], "development")

    def test_the_security_review_is_given_the_points_already_answered_with_a_reason(self):
        from kit.runtime import reviewer_launch
        self.answered()
        found = reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage)
        self.assertEqual([(row["path"], row["line"], row["head"], row["answer"]) for row in found], [("w.yml", 39, RESULT[:12], WHY)])
        self.answered("corrected - guarded")  # the same turn, now answered with a correction: no reason to give
        self.assertEqual(reviewer_launch.answered_findings(BINDING, self.state, 1, self.storage), [])

    def test_the_thread_read_carries_the_side_of_the_diff_and_whether_it_is_outdated(self):
        # the shape GitHub answers a review thread node with (recorded from a read-only call)
        node = dict(id="T1", isResolved=False, isOutdated=False, diffSide="LEFT", path="a.ts", line=54,
                    comments=dict(nodes=[dict(author=dict(login="x"), body="b", createdAt="2026-12-20T16:10:58Z")]))
        found = gate_findings.thread_comments(BINDING, [dict(thread="T1", path="a.ts", line=54)],
                                              read=lambda args: dict(data=dict(node=node)))
        self.assertEqual((found[0]["side"], found[0]["outdated"]), ("LEFT", False))


if __name__ == "__main__":
    unittest.main()
