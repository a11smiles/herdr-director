"""The owner's ruling on a Resolved Question is a decided input of every correction: it is attached as binding text, a
Question it already decides is never raised again, and one already filed that cites it is closed as its duplicate."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import description_rewrite, requirement_correction as rc, rulings
from kit.runtime.authority import canonical
from kit.runtime.plans import read_plan, save_bytes
from test_effects import MemoryStore
from test_requirement_correction import CorrectionCase, NUMBERED, UNNUMBERED, verdict

OWNER_WORDS = "match the prototype, and keep the timed-sets line in the Training section"


def resolved(root, store, number, parent, title, body, *, conflict=None, key=None):
    """Question `number` as the sweep recorded it: assessed, published Resolved, with the owner's answer."""
    archive = Path(root + "/head").with_suffix(".question-evidence")
    action = "act%d" % number
    packet = save_bytes(archive, canonical(dict(issue=number, title=title, body=body, parent=parent,
                                                answer=dict(id=9, body=OWNER_WORDS))))
    report = save_bytes(archive, canonical(dict(issue=number, answer=9, route="resolve", evidence=OWNER_WORDS,
                                                text="Criterion 2 no longer requires timed sets; the line stays in Training.")))
    store.state["actions"][action] = dict(id=action, issue=number, stage="question-sweep", status="settled", epoch=1,
                                          evidence=packet, assessment=report, disposition="approved")
    store.state.setdefault("questionPublications", {})[str(number)] = dict(action=action, destination="Resolved", parent=parent)
    if key:
        store.state.setdefault("productQuestions", {})[key] = dict(issue=789, number=number, parent=parent, status="filed",
                                                                 applied=True, **({"conflict": conflict} if conflict else {}))


class RulingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.cfg = dict(project="o/r", machine="m", witness=temp.name + "/head")
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"), epoch=1)
        resolved(self.root, self.store, 456, 123, "Requirement #123: criterion 2 requires timed sets", "Criterion 2 of #123 says timed sets.",
                 conflict="k1", key="q456")
        resolved(self.root, self.store, 700, 999, "Another Requirement's Question", "Criterion 2.")

    def test_a_requirements_rulings_are_its_resolved_questions_with_the_owners_words_and_cover_what_cites_them(self):
        rows = rulings.ruling_rows(self.cfg, self.store.state, 123)
        self.assertEqual([(row["number"], row["evidence"], row["conflict"]) for row in rows], [(456, OWNER_WORDS, "k1")])
        self.assertEqual(set(rulings.public(rows)[0]), {"number", "title", "text", "evidence", "answer"})
        self.assertEqual(rulings.ruling_rows(self.cfg, self.store.state, 555), [])
        for body, conflict, covered in (("Questions #456 and #789 raised this.", None, True),
                                        ("Criterion 2 vs criterion 6.", None, False),
                                        ("Criterion 5 is vague.", None, False),
                                        ("Nothing cited.", "k1", True)):
            with self.subTest(body=body, conflict=conflict):
                self.assertEqual(bool(rulings.covering(rows, "Ask again", body, conflict)), covered)

    def test_a_question_a_ruling_decides_is_refused_with_the_ruling_and_the_next_packet_says_so(self):
        packet = dict(requirement=dict(number=123))
        with self.assertRaises(rulings.RulingCovers) as caught:
            description_rewrite.raise_question(self.cfg, self.store, dict(slug="o/r"), lambda: True, 789, "r1", packet,
                                               dict(title="Record the ruling on timed sets", body="Questions #456 and #789 raised this."))
        self.assertIn("Question #456 already decided this", str(caught.exception))
        self.assertIn(OWNER_WORDS, str(caught.exception))
        self.assertEqual(list(self.store.state["productQuestions"]), ["q456"])          # nothing was queued
        self.assertEqual(rulings.refused_by(self.store.state, 789), [456])
        description_rewrite.raise_question(self.cfg, self.store, dict(slug="o/r"), lambda: True, 789, "r2", packet,
                                           dict(title="A different decision", body="Where does the footer link go?"))
        self.assertEqual(len(self.store.state["productQuestions"]), 2)                    # an unrelated Question is filed

    def test_a_duplicate_already_filed_is_closed_with_the_ruling_and_the_correction_gets_its_turn_back(self):
        self.store.state["productQuestions"]["q824"] = dict(issue=789, number=824, parent=123, status="filed", digest="d")
        self.store.state["requirementCorrections"] = {"123": dict(status="question", anchor=789, turns=2)}
        edits, out = [], io.StringIO()
        live = dict(number=824, state="open", title="Record the ruling", body="Questions #456 and #819 raised this.")
        args = dict(read=lambda a: live, queue=lambda b, s: dict(items=[dict(issue=824)]), edit=lambda b, n, t: edits.append((n, t)), out=out)
        self.assertEqual(rulings.close_duplicates(self.cfg, self.store, dict(slug="o/r"), lambda: True, **args), [824])
        self.assertEqual([n for n, _ in edits], [824])
        self.assertIn("Question #456 (Resolved)", edits[0][1])
        self.assertIn(OWNER_WORDS, edits[0][1])
        row = self.store.state["productQuestions"]["q824"]
        self.assertEqual((row.get("applied"), row["duplicateOf"]), (None, 456))
        # the ruling is the closed Question's answer, so a Task held on it is given the ruling and released
        from kit.runtime.question_hold import recorded_answer
        answer = recorded_answer(self.cfg, self.store.state, row)
        self.assertEqual((answer["number"], answer["parent"]), (456, 123))
        self.assertEqual(answer["text"], OWNER_WORDS)
        self.assertEqual({k: self.store.state["requirementCorrections"]["123"][k] for k in ("status", "turns")}, dict(status="closed", turns=1))
        self.assertIn("closed as a duplicate of Question #456", out.getvalue())
        self.assertEqual(rulings.close_duplicates(self.cfg, self.store, dict(slug="o/r"), lambda: True, **args), [])
        self.assertEqual(len(edits), 1)

    def test_a_ruling_whose_criterion_the_review_finds_unwritten_is_a_named_fault_every_ten_minutes_until_it_is_amended(self):
        archive = Path(self.root + "/head").with_suffix(".requirement-evidence")
        self.store.state["actions"]["act456"]["settledAt"] = 1000
        review = lambda answer: save_bytes(archive, canonical(dict(
            questions=[dict(issue=456, criteria=[2], reason="r", answer=answer)],
            gaps=[dict(issue=123, reason="Criterion 2 ignores the ruling on #456.")])))
        self.store.state["actions"]["rv"] = dict(id="rv", issue=123, stage="requirement-review", assessment=review(None))
        self.store.state["stages"] = {"123/requirement-review": ["rv"]}
        said, memory = [], {}
        for now in (1000 + 600, 1000 + 900, 1000 + 1000, 1000 + 1500, 1000 + 1600):
            rulings.ruling_faults(self.cfg, self.store.state, memory, now, out=said.append)
        self.assertEqual(said, ["Ruling fault: Question #456 resolved 15 minutes ago and criterion not amended",
                                "Ruling fault: Question #456 resolved 25 minutes ago and criterion not amended"])
        self.store.state["actions"]["rv"]["assessment"] = review(dict(comment=9, quote="q", incorporated=[dict(criterion=2, quote="x")]))
        self.assertEqual(rulings.ruling_faults(self.cfg, self.store.state, {}, 99999, out=said.append), [])
        # a review that holds no finding against the ruling is no fault, written or not
        self.store.state["actions"]["rv"]["assessment"] = save_bytes(archive, canonical(dict(
            questions=[dict(issue=456, criteria=[2], reason="r", answer=None)], gaps=[dict(issue=123, reason="Unrelated.")])))
        self.assertEqual(rulings.ruling_faults(self.cfg, self.store.state, {}, 99999, out=said.append), [])

    def test_a_ruling_cited_in_only_some_of_its_criteria_is_still_a_fault(self):
        archive = Path(self.root + "/head").with_suffix(".requirement-evidence")
        self.store.state["actions"]["act456"]["settledAt"] = 1000
        answer = dict(comment=9, quote="q", incorporated=[dict(criterion=2, quote="x")])
        self.store.state["actions"]["rv"] = dict(id="rv", issue=123, stage="requirement-review", assessment=save_bytes(archive, canonical(dict(
            questions=[dict(issue=456, criteria=[2, 6, 7], reason="r", answer=answer)],
            gaps=[dict(issue=123, reason="Criterion 6 ignores the ruling on #456.")]))))
        self.store.state["stages"] = {"123/requirement-review": ["rv"]}
        said = []
        self.assertEqual(rulings.ruling_faults(self.cfg, self.store.state, {}, 99999, out=said.append), [456])
        answer["incorporated"] = [dict(criterion=i, quote="x") for i in (2, 6, 7)]
        self.store.state["actions"]["rv"]["assessment"] = save_bytes(archive, canonical(dict(
            questions=[dict(issue=456, criteria=[2, 6, 7], reason="r", answer=answer)], gaps=[dict(issue=123, reason="#456 stands.")])))
        self.assertEqual(rulings.ruling_faults(self.cfg, self.store.state, {}, 99999, out=said.append), [])

    def test_a_resolved_question_that_is_still_open_is_closed_once_so_it_blocks_nothing(self):
        live = {"456": dict(state="open", type=dict(name="Question")), "700": dict(state="closed", type=dict(name="Question"))}
        closed, out = [], io.StringIO()
        binding = dict(slug="o/r", project=dict(tracker=dict(questions=dict(type="Question"))))
        seen = set()
        args = dict(read=lambda a: live[a[1].rsplit("/", 1)[1]], edit=lambda b, n: closed.append(n), out=out)
        self.assertEqual(rulings.close_resolved(self.cfg, self.store, binding, lambda: True, seen, **args), [456])
        self.assertEqual(rulings.close_resolved(self.cfg, self.store, binding, lambda: True, seen, **args), [])
        self.assertEqual((closed, seen), ([456], {"456", "700"}))
        self.assertIn("Question #456 closed", out.getvalue())

    def test_closing_builds_the_editors_real_argv_and_a_failure_is_said_once_and_retried_later(self):
        from kit.runtime import planning_filing
        calls = []
        def run(argv, **kw):
            calls.append(argv)
            return type("R", (), dict(returncode=0, stderr=""))()
        with patch("kit.runtime.config.registered_program", return_value="/p/edit-issue.sh"), \
                patch("kit.runtime.pull_review.review_checkout") as checkout, patch("subprocess.run", run):
            checkout.return_value.__enter__.return_value = dict(root="/r")
            rulings._close(dict(slug="o/r"), 456)
            rulings.COMMENTED.clear()
            rulings._edit(dict(slug="o/r"), 457, "text")
        self.assertEqual(calls, [["/p/edit-issue.sh", "close", "456"], ["/p/edit-issue.sh", "comment", "457", "-"],
                                 ["/p/edit-issue.sh", "close", "457"]])
        self.assertTrue(all(type(part) is str for argv in calls for part in argv))
        memory, out, now = {}, io.StringIO(), [100]
        broken = lambda: (_ for _ in ()).throw(TypeError("bad argv"))
        for at in (100, 110, 200):
            now[0] = at
            self.assertFalse(rulings.contained("Question #456 close", broken, memory=memory, out=out, clock=lambda: now[0]))
        self.assertEqual(out.getvalue().count("Ruling fault: Question #456 close not written"), 1)
        self.assertEqual(memory["Question #456 close"][0], 2)
        self.assertTrue(rulings.contained("Question #456 close", lambda: None, memory=memory, out=out, clock=lambda: 900))
        self.assertEqual(memory, {})


class CorrectionRulingTests(unittest.TestCase):
    def test_the_correction_is_given_every_ruling_and_a_question_it_decides_is_dropped_and_the_next_turn_says_so(self):
        case = CorrectionCase(methodName="step")
        case.setUp()
        self.addCleanup(case.doCleanups)
        resolved(Path(case.cfg["witness"]).parent.as_posix(), case.store, 456, 32, "Requirement #32: criterion 2 requires timed sets",
                 "Criterion 2 of #32 says timed sets.", key="q456")
        case.store.state["productQuestions"]["q456"]["issue"] = 999            # raised for another Task: the old packet missed it
        case.step(verdict())
        packet = case.sent[0]["packet"]
        self.assertEqual([row["number"] for row in packet["rulings"]], [456])
        self.assertIn(456, [row["number"] for row in packet["questions"]])
        self.assertNotIn("refused", packet)
        self.assertIn("packet.rulings", rc.BRIEF)
        case.settle(dict(requirement=32, question=dict(title="Record the ruling on timed sets", body="Question #456 raised this.")))
        self.assertEqual(case.step(), rc.CORRECTING)
        self.assertEqual(case.asked, [])
        self.assertEqual([row["number"] for row in case.store.state["productQuestions"].values()], [456])
        self.assertIn("correction's question was refused", case.out.getvalue())
        case.step(verdict())
        self.assertEqual(len(case.sent), 2)
        self.assertEqual(case.sent[1]["packet"]["refused"], [456])


if __name__ == "__main__":
    unittest.main()
