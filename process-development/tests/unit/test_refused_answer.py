"""A Governor answer is checked against the case as it reads, and an answer the process refuses is no outage."""
import contextlib
import io
import json
import unittest
from unittest.mock import Mock

from kit.runtime import governor, refused_answer, stop_rulings
from kit.runtime.dispatch import Refused
from test_stop_rulings import harness, stopped_task

# The shape of a stop case's evidence: facts written as one JSON text, with a plan step that names a heading in
# quotation marks and the worker's own words, which are JSON with line breaks, held as a string.
FACTS = dict(question="Work on this Task stopped. Choose how it goes on.",
             stop=dict(stage="refinement", step='Change to `infra/README.md`: under "GitHub environment protections", add a '
                       'short "Current state" note stating that the live environments match the table.'),
             turns=[dict(turn=3, verdict="referred-to-owner", workerWrote=json.dumps(dict(
                 kind="criterion-gap", criterion="The checked-in `pnpm check:environments` command exits successfully.",
                 explanation='The validator answers "missing plan scope"\nfor a plan with no path.'), indent=0))],
             writtenCriteria=["AC1"])
EVIDENCE = json.dumps(FACTS, sort_keys=True, ensure_ascii=False)


def packet(evidence=EVIDENCE):
    import hashlib
    return dict(project="r", issue=7, action="stop/task/c1/0", risk="medium", category="implementation",
                options=["resume-with-turns", "hold-for-process-repair"], nextActors=["developer"], criteria=["AC1"],
                evidence=evidence, measurement=hashlib.sha256(evidence.encode()).hexdigest())


def ruling(case, quote):
    return dict(case, actor="claude-governor", model="opus", indeterminate=False, choice="hold-for-process-repair",
                criterion="AC1", nextActor="developer", closure="Repair the validator.", decidingEvidence=quote)


class QuoteTests(unittest.TestCase):
    def test_a_passage_with_a_quotation_mark_or_a_line_break_is_a_quote_of_the_case_as_it_reads(self):
        self.assertIn('\\"GitHub environment protections\\"', EVIDENCE, "the written form escapes the marks")
        for name, quote in (
                ("a sentence with quotation marks", 'under "GitHub environment protections", add a short "Current state" note'),
                ("the worker's words across a line break", 'The validator answers "missing plan scope"\nfor a plan with no path.'),
                ("the same with the break read as a space", 'The validator answers "missing plan scope" for a plan with no path.'),
                ("the written form, as before", 'under \\"GitHub environment protections\\", add'),
                ("a plain sentence, as before", "Work on this Task stopped."),
                ("fields of the written form", '"stage": "refinement"')):
            with self.subTest(name):
                self.assertTrue(governor.quoted(quote, EVIDENCE))
                self.assertEqual(governor.proposed_route(packet(), ruling(packet(), quote), dict(harness="claude", model="opus"))["route"],
                                 "implement")

    def test_words_that_are_not_in_the_case_are_still_refused(self):
        for name, quote in (("a paraphrase", "The validator rejects a plan with no path."),
                            ("two passages joined", 'Work on this Task stopped. The validator answers "missing plan scope"'),
                            ("words in another order", "stopped Task this on Work."), ("nothing", "  "), ("no text", None)):
            with self.subTest(name):
                self.assertFalse(governor.quoted(quote, EVIDENCE))
        self.assertTrue(governor.quoted("plain words", "evidence of plain  words\nthat is no JSON"))
        self.assertFalse(governor.quoted("plain words", None))


class RefusedAnswerTests(unittest.TestCase):
    def test_a_refused_answer_is_told_from_an_outage_in_the_result(self):
        check = "governor deciding evidence must quote the authenticated case"
        refused = governor.no_ruling("stop/task/c1/0", governor.invocation_failure(Refused(check)))
        out = governor.no_ruling("stop/task/c1/0", dict(kind="timeout", seconds=300))
        self.assertEqual((refused["reason"], refused["refused"]), ("governor answer refused: " + check, check))
        self.assertEqual((out["reason"], "refused" in out, governor.no_ruling("a", None)["reason"]),
                         (stop_rulings.OUTAGE, False, stop_rulings.OUTAGE))

    def test_the_second_answer_refused_by_the_same_check_on_a_stop_is_final_and_a_closed_stop_is_asked_afresh(self):
        case, other = dict(action="stop/task/c1/2"), dict(action="stop/task/c2/0")
        result = dict(route="owner", reason="governor answer refused: check A", refused="check A")
        first = refused_answer.mark(dict(case="stop/task/c1/0"), result)
        self.assertEqual((first["refusedAnswer"], first.get("retry"), "closed" in first), ("check A", True, False))
        record = dict(governorRulings=[dict(first, stage="stop"), dict(stage="stop", case="stop/task/c1/1", outage=True)])
        plain = dict(route="owner", reason="x")
        self.assertIs(refused_answer.bound(record, case, plain), plain)
        self.assertNotIn("final", refused_answer.bound(record, other, result), "another stop")
        self.assertNotIn("final", refused_answer.bound(record, case, dict(result, refused="check B")), "another check")
        final = refused_answer.bound(record, case, result)
        self.assertEqual((final["final"], final["reason"]), (True, refused_answer.closing("check A")))
        last = refused_answer.mark(dict(stage="stop", case="stop/task/c1/2"), final)
        self.assertEqual((last.get("closed"), "retry" in last), (True, False))
        record["governorRulings"].append(last)
        self.assertNotIn("final", refused_answer.bound(record, dict(action="stop/task/c1/3"), result))

    def test_a_stop_whose_answer_is_refused_is_asked_once_more_and_then_held_and_said_once(self):
        cfg, store = harness(self, stopped_task())
        asked = []

        def paraphrasing(case):
            asked.append(case["action"])
            return dict(ruling=dict(ruling(case, "words that are not in the case"), model="opus"), signature="signed")
        heard, now = io.StringIO(), 20
        for _ in range(4):
            now += stop_rulings.RETRY
            with contextlib.redirect_stderr(heard):
                stop_rulings.rule(cfg, store, Mock(), evaluate=paraphrasing, clock=lambda: now)
        task = store.state["tasks"]["7"]
        check = "governor deciding evidence must quote the authenticated case"
        rows = task["governorRulings"]
        self.assertEqual(len(asked), 2, "the stop is asked once more and never again")
        self.assertEqual([(row.get("refusedAnswer"), row.get("retry"), row.get("closed"), row.get("outage")) for row in rows],
                         [(check, True, None, None), (check, None, True, None)])
        self.assertEqual(rows[0]["reason"], "governor answer refused: " + check)
        own = task["ownerDecision"]
        self.assertTrue(own["defect"])
        self.assertIn(refused_answer.closing(check), own["reason"])
        said = [line for line in heard.getvalue().splitlines() if "Governor ruling on its stop" in line]
        self.assertEqual(said, ["Task #7 Governor ruling on its stop: none, governor answer refused: " + check,
                                "Task #7 Governor ruling on its stop: hold-for-process-repair by default, "
                                + refused_answer.closing(check)])
        self.assertIn("held for process repair by default", said[1])

        # An answer already asked again in its own turn with the field named is not asked a third time.
        cfg, store = harness(self, stopped_task())
        lacking = "governor ruling lacks an assigned criterion, next actor or closure condition: criterion"
        turns = []

        def refused_twice(case):
            turns.append(case["action"])
            error = Refused(lacking)
            error.reasked = True
            raise error
        heard = io.StringIO()
        for _ in range(3):
            now += stop_rulings.RETRY
            with contextlib.redirect_stderr(heard):
                stop_rulings.rule(cfg, store, Mock(), evaluate=refused_twice, clock=lambda: now)
        task = store.state["tasks"]["7"]
        self.assertEqual(len(turns), 1)
        self.assertEqual([(row.get("refusedAnswer"), row.get("closed"), row.get("outage")) for row in task["governorRulings"]],
                         [(lacking, True, None)])
        self.assertTrue(task["ownerDecision"]["defect"])
        self.assertIn(refused_answer.closing(lacking), task["ownerDecision"]["reason"])
        self.assertIn("Task #7 Governor ruling on its stop: hold-for-process-repair by default, " + refused_answer.closing(lacking),
                      heard.getvalue())


class AskedAgainTests(unittest.TestCase):
    def test_a_refused_answer_is_asked_again_in_the_same_turn_with_the_field_named_and_a_second_refusal_says_so(self):
        import tempfile
        case = packet()
        good = dict(choice="hold-for-process-repair", criterion="AC1", nextActor="developer", closure="Repair the gate.",
                    decidingEvidence="Work on this Task stopped.", indeterminate=False)
        target = dict(harness="claude", model="opus")

        def provider(answers, prompts):
            def run(cmd, **kwargs):
                prompts.append(kwargs["input"])
                text = answers[min(len(prompts), len(answers)) - 1]
                return Mock(stdout="\n".join(map(json.dumps, [
                    dict(type="assistant", message=dict(model="opus", content=[dict(type="text", text=text)])),
                    dict(type="result", subtype="success", is_error=False, num_turns=1, usage=dict(output_tokens=4))])))
            return run
        lacking = "governor ruling lacks an assigned criterion, next actor or closure condition: "
        for name, first, check in (("a criterion that is not the case's", dict(good, criterion="AC9"), lacking + "criterion"),
                                   ("no actor and no closure", dict(good, nextActor="governor", closure=" "), lacking + "nextActor, closure"),
                                   ("words not in the case", dict(good, decidingEvidence="A paraphrase."),
                                    "governor deciding evidence must quote the authenticated case"),
                                   ("another shape", dict(choice="hold-for-process-repair"), "unexpected governor answer shape"),
                                   ("no JSON", None, "the answer was not one JSON object")):
            with self.subTest(name), tempfile.TemporaryDirectory() as scratch:
                prompts = []
                texts = ["I hold it." if first is None else json.dumps(first), json.dumps(good)]
                made = governor.invoke(case, scratch, Mock(), "key", target=target, run=provider(texts, prompts))
                self.assertEqual(made["ruling"]["criterion"], "AC1")
                self.assertEqual(len(prompts), 2)
                self.assertNotIn("was refused by the process", prompts[0])
                self.assertIn(json.dumps(case), prompts[1], "the same case is put again")
                self.assertIn("Your answer to this case was refused by the process: " + check + ".", prompts[1])
                self.assertIn('criterion is copied exactly from ["AC1"] or is null when the stop is about no criterion', prompts[1])
                self.assertEqual(made["answers"], texts, "both answers are handed on for the case record")
                self.assertIn('nextActor is exactly one of ["developer"]', prompts[1])
        with tempfile.TemporaryDirectory() as scratch:
            # A stop may be ruled under no criterion (a held gate is about none); every other case names one.
            prompts, unnamed = [], json.dumps(dict(good, criterion=None))
            made = governor.invoke(case, scratch, Mock(), "key", target=target, run=provider([unnamed], prompts))
            self.assertEqual((made["ruling"]["criterion"], made["result"]["criterion"], len(prompts)), (None, None, 1))
            prompts, other = [], dict(case, action="implementation/abc")
            made = governor.invoke(other, scratch, Mock(), "key", target=target, run=provider([unnamed, json.dumps(good)], prompts))
            self.assertEqual((made["ruling"]["criterion"], len(prompts)), ("AC1", 2))
            self.assertIn(lacking + "criterion.", prompts[1])
            self.assertIn('criterion is copied exactly from ["AC1"] and never null', prompts[1])
        with tempfile.TemporaryDirectory() as scratch:
            prompts = []
            with self.assertRaises(Refused) as twice:
                governor.invoke(case, scratch, Mock(), "key", target=target,
                                run=provider([json.dumps(dict(good, criterion="AC9"))], prompts))
            self.assertEqual((len(prompts), str(twice.exception)), (2, lacking + "criterion"))
            self.assertEqual(twice.exception.answers, [json.dumps(dict(good, criterion="AC9"))] * 2)
            result = governor.no_ruling(case["action"], governor.invocation_failure(twice.exception))
            self.assertEqual((result["refused"], result["reasked"]), (lacking + "criterion", True))
            final = refused_answer.bound(dict(governorRulings=[]), case, result)
            self.assertEqual((final["final"], final["reason"]), (True, refused_answer.closing(lacking + "criterion")))
            self.assertIn("it is held for process repair by default", final["reason"])
            # A refusal no second answer can change is not asked again: the provider used a tool.
            prompts = []

            def tooled(cmd, **kwargs):
                prompts.append(kwargs["input"])
                return Mock(stdout="\n".join(map(json.dumps, [
                    dict(type="assistant", message=dict(model="opus", content=[dict(type="tool_use")])),
                    dict(type="result", subtype="success", is_error=False, num_turns=1, usage=dict(output_tokens=4))])))
            with self.assertRaises(Refused) as once:
                governor.invoke(case, scratch, Mock(), "key", target=target, run=tooled)
            self.assertEqual((len(prompts), getattr(once.exception, "reasked", False)), (1, False))


class KeptAnswerTests(unittest.TestCase):
    def test_what_the_provider_answered_is_kept_with_the_case_accepted_or_refused_and_the_line_names_the_file(self):
        import tempfile
        from pathlib import Path
        from kit.runtime.authority import canonical
        import hashlib
        cfg, store = harness(self, stopped_task())
        seen = {}

        def build(cfg, state, issue, record, own, **_):
            made = stop_rulings.case(cfg, state, issue, record, own)
            seen["digest"] = hashlib.sha256(canonical(made)).hexdigest()
            return made
        raw = '{"choice": "hold-for-process-repair", "criterion": "AC9"}'

        def refusing(case):
            error = Refused("governor ruling lacks an assigned criterion, next actor or closure condition: criterion")
            error.reasked, error.answers = True, [raw, "x" * 40000]
            raise error
        heard = io.StringIO()
        with contextlib.redirect_stderr(heard):
            stop_rulings.rule(cfg, store, Mock(), evaluate=refusing, clock=lambda: 20 + stop_rulings.RETRY, build=build)
        kept = Path(cfg["governorEvidence"]) / (seen["digest"] + ".answers.json")
        record = json.loads(kept.read_text())
        self.assertEqual((record["answers"][0], len(record["answers"][1]), record["issue"]), (raw, governor.ANSWER_LIMIT, 7))
        self.assertEqual(record["refused"], "governor ruling lacks an assigned criterion, next actor or closure condition: criterion")
        self.assertEqual(kept.stat().st_mode & 0o077, 0)
        self.assertIn("closure condition: criterion (the answer is kept in " + kept.name + ")", heard.getvalue())
        action = next(row for row in store.state["actions"].values() if row.get("stage") == "governor")
        self.assertEqual(action["diagnostic"]["answers"], kept.name)
        # An accepted answer is kept the same way, and the signed record does not carry it.
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / "abc"
            self.assertEqual(governor.keep_answers(artifact, packet(), ["the answer"]), "abc.answers.json")
            self.assertEqual(json.loads((Path(tmp) / "abc.answers.json").read_text())["refused"], None)
            self.assertIsNone(governor.keep_answers(artifact, packet(), []))
        events = [dict(type="assistant", message=dict(model="opus", content=[dict(type="thinking"), dict(type="text", text="one")])),
                  dict(type="result")]
        self.assertEqual(governor.answer_text("\n".join(map(json.dumps, events)), "claude"), "one")
        self.assertEqual(governor.answer_text("no JSON at all", "claude"), "no JSON at all")


if __name__ == "__main__":
    unittest.main()
