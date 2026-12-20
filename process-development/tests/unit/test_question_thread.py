import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.question_sweep import EVIDENCE_BRIEF, advance_sweep, question_evidence, repair_candidates, verify_answer
from kit.runtime.plans import save_bytes
from kit.runtime.authority import canonical
from test_question_sweep_branches import SweepRecoveryTests as recovery
from unittest.mock import Mock
from kit.runtime.dispatch import BudgetExhausted, acknowledge, new_state, reserve, settle
from test_question_sweep import QuestionPublicationTests as base

MARK = "<!-- process-question-review:%s -->\n"
FIRST = "1. Where does the work go?\n   (a) In Task #123.\n   (b) In a separate item.\n2. Which source?\n   (a) The profile call.\n   (b) The sign-in."
SECOND = "Point A: pick.\n- A1: in #123.\n- A2: separate."


class Fixture:

    def row(self, ident, body, login="owner", at=None):
        at = at or f"2026-12-03T00:00:{ident:02d}Z"
        return dict(id=ident, body=body, user=dict(login=login), created_at=at, updated_at=at,
                    issue_url="https://api.github.com/repos/r/issues/456")

    def built(self, rows, **kwargs):
        replies = iter([dict(number=456, state="open", type=dict(name="Question"), title="Which?", body="Question text"),
                        dict(number=123, repository_url="https://api.github.com/repos/r"), [rows]])
        return question_evidence(self.binding, 456, read=lambda args: next(replies), **kwargs)

    def rows(self):
        # the process posts through the owner's own account, so only the marker tells its comments apart
        return [self.row(1, "Option A, but warn first."), self.row(2, MARK % "f1" + FIRST),
                self.row(3, "1. b\n2. a"), self.row(4, MARK % "f2" + SECOND), self.row(5, "A1")]

    def verify(self, packet, **fields):
        report = dict(issue=456, answer=packet["answer"]["id"], route="resolve", text="t", evidence="A1")
        verify_answer(packet, dict(issue=456), dict(report, **fields), "approved")

class ThreadTests(Fixture, unittest.TestCase):
    setUp = base.setUp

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


DEFECT = "Your latest reply could not be matched to its choices: this review had your replies but not the text of the questions."


class RepairTests(Fixture, unittest.TestCase):
    setUp = base.setUp
    prepare = recovery.prepare
    tick = recovery.tick

    def defective_rows(self):
        return self.rows() + [self.row(6, MARK % "f3" + DEFECT)]

    def candidates(self, rows, state=None):
        slots = dict(self.store.state, **(state or {}))
        def read(args):
            if "--slurp" in args:
                return [rows]
            return dict(number=456, state="open", type=dict(name="Question"))
        return repair_candidates(self.binding, slots, read=read, queue=lambda b, status, read=None: dict(items=[dict(issue=456)]))

    def test_only_a_defective_trailing_follow_up_with_a_readable_thread_is_reassessed_and_once(self):
        self.assertEqual([c["repair"] for c in self.candidates(self.defective_rows())], [6])
        self.assertEqual(self.candidates(self.rows() + [self.row(6, MARK % "f3" + "Which identity source?")]), [])
        self.assertEqual(self.candidates(self.rows()[:2] + [self.row(3, MARK % "f3" + DEFECT)]), [])
        self.assertEqual(self.candidates(self.defective_rows(), dict(questionRepairs={"456": [6]})), [])
        self.assertEqual(self.candidates(self.defective_rows(), dict(jobs=dict(s=dict(job="question-sweep", state="reserved", issues=[456])))), [])

    def test_the_reassessment_packet_names_the_void_follow_ups_and_keeps_the_reply_the_earlier_one_answered(self):
        packet = self.built(self.defective_rows() + [self.row(7, MARK % "f4" + "Later.")], repair=6)
        self.assertEqual(packet["withdrawnFollowUps"], [6])
        self.assertEqual([c["id"] for c in packet["thread"]], [1, 2, 3, 4, 5])
        self.assertEqual((packet["answer"]["id"], packet["respondsTo"]["id"], packet["followUpRounds"]), (5, 4, 2))
        self.assertIsNone(self.built(self.rows(), repair=6))
        self.assertNotIn("withdrawnFollowUps", self.built(self.defective_rows()))
        with self.assertRaisesRegex(Refused, "withdrawn one"):
            self.verify(packet, route="follow-up", text="Which identity source?")
        self.verify(packet, route="follow-up", text="Which identity source?", reason="The replies leave it open.")

    def test_a_reassessment_is_recorded_against_its_follow_up_and_is_not_repeated_after_a_restart(self):
        packet = self.built(self.defective_rows(), repair=6)
        self.prepare(repairs={"2": 6})
        packet.update(issue=2, parent=1)
        digest = save_bytes(self.archive, canonical(packet))
        report = dict(issue=2, answer=5, route="resolve", text="Separate item.", evidence="A1")
        self.store.state["actions"] = {"a": dict(id="a", cause="question/" + digest, slot="first", issue=2, status="settled",
                                                 disposition="approved", evidence=digest, epoch=1,
                                                 assessment=save_bytes(self.archive, canonical(report)))}
        self.store.state["stages"] = {"2/question-sweep": ["a"]}
        publish = Mock(return_value="Resolved")
        seen = []
        def observe(binding, number, **kwargs):
            seen.append(kwargs)
            return packet
        asked = lambda binding, status, **k: dict(items=[dict(issue=2)])
        self.tick(observe, asked, publish)
        self.assertEqual(seen[0], dict(repair=6))
        self.assertEqual(self.store.state["questionRepairs"], {"2": [6]})
        self.assertEqual(self.store.state["jobs"]["first"]["decisions"], {"2": "Resolved"})
        self.store.state["jobs"]["second"] = dict(job="question-sweep", issues=[2], decisions={}, state="reserved", repairs={"2": 6})
        advance_sweep(self.cfg, self.store, self.binding, "second", lambda: True, None, observe=observe, queue=asked, publish=publish)
        self.assertEqual(self.store.state["jobs"]["second"]["decisions"], {"2": "already-published"})
        self.assertEqual(publish.call_count, 1)

    def test_a_later_answer_supersedes_an_earlier_one_in_the_briefs_example(self):
        self.assertIn("a later answer supersedes", EVIDENCE_BRIEF.casefold())
        rows = [self.row(1, "A1"), self.row(2, MARK % "f1" + "2. Where?\n(a) In the Task.\n(b) In a separate item."),
                self.row(3, "2. b")]
        packet = self.built(rows)
        self.verify(packet, text="The identity work goes in a separate item; this replaces the earlier choice of the Task.", evidence="2. b")
        self.assertIn("2. b", EVIDENCE_BRIEF)


class TurnLimitTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("repo1")
        self.state["epoch"] = 3

    def assess(self, cause, **kwargs):
        row = reserve(self.state, 456, "question-sweep", cause, 3, verified_delivery_head=True, **kwargs)
        acknowledge(self.state, row["id"], 3, "terminal:1")
        settle(self.state, row["id"], 3, "approved")
        return row

    def spend(self, count):
        return [self.assess(f"question/{i}") for i in range(count)]

    def test_a_reassessment_runs_under_its_own_allowance_even_when_the_ordinary_limit_is_spent(self):
        self.spend(5)
        with self.assertRaises(BudgetExhausted):
            self.assess("question/ordinary")
        row = self.assess("question/reassess", reassessment=True)
        self.assertEqual(row["id"], self.state["stages"]["456/question-sweep"][-1])

    def test_assessments_whose_follow_ups_were_defects_stop_counting_against_the_limit(self):
        rows = self.spend(5)
        for row in rows[1:4]:
            self.state["actions"][row["id"]]["voided"] = True
        for cause in ("a-genuine-later-reply", "another", "and-a-third"):
            self.assess("question/" + cause)
        with self.assertRaises(BudgetExhausted):
            self.assess("question/one-too-many")


class DefectMarkerTests(Fixture, unittest.TestCase):
    setUp = base.setUp

    def test_the_reassessment_packet_names_every_defect_follow_up_by_its_assessment_marker(self):
        rows = [self.row(1, "Option A"), self.row(2, MARK % "f1" + FIRST), self.row(3, "1. b"),
                self.row(4, MARK % "f2" + "The wording was not available for this review."), self.row(5, "2. a"),
                self.row(6, MARK % "f3" + DEFECT)]
        packet = self.built(rows, repair=6)
        self.assertEqual(packet["defectMarkers"], ["f2", "f3"])
        self.assertNotIn("defectMarkers", self.built(rows))


class CandidateReadTests(Fixture, unittest.TestCase):
    setUp = base.setUp

    def read(self, rows):
        def read(args):
            return [rows] if "--slurp" in args else dict(number=456, state="open", type=dict(name="Question"))
        return read

    def consider(self, rows, state):
        said = []
        found = repair_candidates(self.binding, dict(state), read=self.read(rows), say=said.append,
                                  queue=lambda b, status, read=None: dict(items=[dict(issue=456)]))
        return found, said

    def test_stale_complete_slots_do_not_hold_a_void_trailing_follow_up_and_the_read_is_said(self):
        rows = self.rows() + [self.row(6, MARK % "f3" + DEFECT)]
        stale = {f"p/question-sweep/{i}": dict(job="question-sweep", state="complete", issues=[456], decisions={"456": "Asked"})
                 for i in range(4)}
        found, said = self.consider(rows, dict(jobs=stale))
        self.assertEqual([c["repair"] for c in found], [6])
        self.assertEqual(said, ["Question reassessment read 1 Asked: #456 (follow-up 6) taken"])

    def test_a_question_left_is_said_with_its_reason_and_a_plain_asked_question_says_nothing(self):
        rows = self.rows() + [self.row(6, MARK % "f3" + DEFECT)]
        held = dict(jobs={"p/question-sweep/s": dict(job="question-sweep", state="reserved", issues=[456], decisions={})})
        found, said = self.consider(rows, held)
        self.assertEqual((found, said), ([], ["Question reassessment read 1 Asked: none taken; left: "
                                              "#456 is held by the open sweep slot p/question-sweep/s"]))
        found, said = self.consider(rows, dict(questionRepairs={"456": [6]}))
        self.assertIn("#456 follow-up 6 was already reassessed", said[0])
        self.assertEqual(self.consider(self.rows() + [self.row(6, MARK % "f3" + "Which source?")], {}), ([], []))
