import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.question_sweep import EVIDENCE_BRIEF, question_evidence, verify_answer
from test_question_sweep import QuestionPublicationTests as base

MARK = "<!-- process-question-review:%s -->\n"
FIRST = "1. Where does the work go?\n   (a) In Task #123.\n   (b) In a separate item.\n2. Which source?\n   (a) The profile call.\n   (b) The sign-in."
SECOND = "Point A: pick.\n- A1: in #123.\n- A2: separate."


class ThreadTests(unittest.TestCase):
    setUp = base.setUp

    def row(self, ident, body, login="owner", at=None):
        at = at or f"2026-12-03T00:00:{ident:02d}Z"
        return dict(id=ident, body=body, user=dict(login=login), created_at=at, updated_at=at,
                    issue_url="https://api.github.com/repos/r/issues/456")

    def built(self, rows):
        replies = iter([dict(number=456, state="open", type=dict(name="Question"), title="Which?", body="Question text"),
                        dict(number=123, repository_url="https://api.github.com/repos/r"), [rows]])
        return question_evidence(self.binding, 456, read=lambda args: next(replies))

    def rows(self):
        # the process posts through the owner's own account, so only the marker tells its comments apart
        return [self.row(1, "Option A, but warn first."), self.row(2, MARK % "f1" + FIRST),
                self.row(3, "1. b\n2. a"), self.row(4, MARK % "f2" + SECOND), self.row(5, "A1")]

    def verify(self, packet, **fields):
        report = dict(issue=456, answer=packet["answer"]["id"], route="resolve", text="t", evidence="A1")
        verify_answer(packet, dict(issue=456), dict(report, **fields), "approved")

    def test_the_packet_carries_the_whole_conversation_in_order_with_roles_by_marker(self):
        packet = self.built(self.rows())
        self.assertEqual(packet["body"], "Question text")
        self.assertEqual([(c["id"], c["role"]) for c in packet["thread"]],
                         [(1, "owner"), (2, "process-follow-up"), (3, "owner"), (4, "process-follow-up"), (5, "owner")])
        self.assertEqual(packet["thread"][1]["marker"], "f1")
        self.assertEqual(packet["thread"][1]["body"], FIRST)
        self.assertEqual(packet["answer"]["id"], 5)
        self.assertEqual(packet["respondsTo"], dict(id=4, marker="f2", body=SECOND))
        self.assertEqual(packet["followUpRounds"], 2)

    def test_follow_ups_after_the_latest_reply_do_not_change_the_packet(self):
        rows = self.rows()
        before = self.built(rows)
        self.assertEqual(self.built(rows + [self.row(6, MARK % "f3" + "More?"), self.row(7, MARK % "x" + "Closed.")]), before)

    def test_a_labelled_reply_resolves_against_the_follow_up_it_answers(self):
        packet = self.built(self.rows())
        self.assertIn("A1: in #123", packet["respondsTo"]["body"])
        self.assertIn("A1", packet["answer"]["body"])
        self.verify(packet)
        for words in ("respondsTo.body", "accumulated across all rounds", "do not ask it again", "followUpRounds", "reason"):
            self.assertIn(words, EVIDENCE_BRIEF)
        self.assertIn('answer.body is "1. b"', EVIDENCE_BRIEF)
        brief_packet = dict(issue=456, parent=123, answer=dict(id=9, body="1. b"),
                            respondsTo=dict(id=8, body="1. Where does the work go? (a) In the Task. (b) In a separate item."))
        verify_answer(brief_packet, dict(issue=456), dict(issue=456, answer=9, route="resolve", text="Separate item.",
                                                          evidence="1. b"), "approved")

    def test_a_follow_up_claiming_the_earlier_text_was_unavailable_is_refused_only_when_the_packet_has_it(self):
        packet = self.built(self.rows())
        claim = "The record available for this review does not include the text that defines item 1, so we have not interpreted it."
        with self.assertRaisesRegex(Refused, "carries it as respondsTo"):
            self.verify(packet, route="follow-up", text=claim, reason="r")
        self.verify(packet, route="follow-up", text="Is the identity part of #123 or separate?", reason="The reply names no source.")
        first = self.built(self.rows()[:1])
        self.assertIsNone(first["respondsTo"])
        self.verify(first, route="follow-up", text=claim, evidence="Option A")

    def test_the_third_follow_up_needs_a_stated_reason_and_none_is_asked_to_resolve(self):
        packet = self.built(self.rows())
        with self.assertRaisesRegex(Refused, "already had 2 follow-ups"):
            self.verify(packet, route="follow-up", text="More?")
        with self.assertRaisesRegex(Refused, "only for a follow-up"):
            self.verify(packet, reason="x")
        self.verify(packet)
        self.assertEqual(self.built(self.rows()[:3])["followUpRounds"], 1)
        with self.assertRaisesRegex(Refused, "after two earlier rounds"):
            self.verify(self.built(self.rows()[:3]), route="follow-up", text="More?", reason="x", evidence="1. b")



class ResolutionTests(unittest.TestCase):
    setUp = base.setUp
    read = base.read
    publish = base.publish

    def test_the_resolution_applied_to_the_task_links_every_round_of_owner_replies(self):
        self.interrupt = False
        thread = [dict(id=i, role="owner" if i % 2 else "process-follow-up") for i in (1, 2, 3, 4, 5)]
        self.packet.update(thread=thread, answer=dict(id=5, body="A1"))
        self.report.update(answer=5, text="Separate item; warn first; keep sets.", evidence="A1")
        self.publish()
        body = self.notes[self.posts[0]][0]["body"]
        self.assertIn("Separate item; warn first; keep sets.", body)
        self.assertEqual([body.count(f"#issuecomment-{i}") for i in (1, 2, 3, 5)], [1, 0, 1, 1])
