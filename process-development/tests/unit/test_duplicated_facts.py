"""One fact, one answer: the facts the gate audit found computed in more than one place (its section 6, D1-D22).

Each row feeds the input the audit names to the functions that compute the fact and records what each says.
"agree": they must say the same. "differ": they are known to say different things, with the written reason; the row
fails when they come to agree, so the reason is removed with the difference. "unfed": the row cannot be fed in a
unit test, with the reason."""
import copy
import inspect
import runpy
import unittest
from pathlib import Path

import kit
from kit.runtime import (broker, convergence, director, dispatch, issue_team, owner_park, owner_stop, plans, review_threads,
                         scope_amendment, seat_yield, stop_rulings, worker_receipts, workflow)
from kit.runtime.dispatch import Refused


def turn(key, issue, stage, **more):
    return dict(dict(id=key, issue=issue, stage=stage, status="settled", disposition="approved", epoch=1, settledAt=10), **more)


def journal(*rows, **more):
    stages = {}
    for row in rows:
        stages.setdefault("%d/%s" % (row["issue"], row["stage"]), []).append(row["id"])
    return dict(dict(project="o/r", epoch=1, owner=dict(machine="m", terminal="t0"), actions={row["id"]: row for row in rows},
                     stages=stages, tasks={}, migrationInventory={}, issueTeams={}), **more)


def d1():
    state = journal(turn("a", 1, "plan", disposition="interrupted", plan="p"),
                    turn("b", 1, "conformance", disposition="interrupted", inputHead="h"))
    return broker.plan_reviewed(state, 1, "p"), review_threads.confirmed_head(state, 1, "h"), bool(dispatch.review_receipts(state, 1, "plan"))


def d2():
    # The lead's step and the yield of its seat ask the dispatch's own admission, no second copy of its rules.
    return tuple("workflow.stage_refusal(" in inspect.getsource(module) for module in (issue_team, seat_yield))


def d3():
    task = dict(historyBaseline=dict(remaining={}))
    state = journal(tasks={"1": task})
    spent = bool(dispatch.exhausted_stages(state, task, 1, ["qa"]))
    left = dispatch.stage_turns(state, "qa", "1/qa", task, existing_qa=False, train_repair=False, repair_worker=False)
    return spent, left <= 0


def d4():
    yielded = turn("b", 1, "refinement", disposition="interrupted", idleClosed=dict(seatYielded=True))
    before, after = journal(turn("a", 1, "refinement")), journal(turn("a", 1, "refinement"), yielded)
    return (dispatch.uncounted(yielded), seat_yield.mark(before, 1) == seat_yield.mark(after, 1),
            stop_rulings.ran(before, 1) == stop_rulings.ran(after, 1))


def d9():
    lead = turn("l", 1, "issue-team", disposition="interrupted")
    state = journal(lead, tasks={"1": dict(stage="development", slotEpoch=1)}, issueTeams={"1": "l"})
    return 1 in director.occupied_issues(state, ()), director.seat_held(state, 1), 1 in director.teamed_issues(state)


def scope_answers(lines):
    text = "## Scope\n" + "\n".join(lines) + "\n"
    script = runpy.run_path(str(Path(list(kit.__path__)[0]) / "scripts/plan_review.py"))
    answers = []
    for read in (lambda: plans.extract_scope(text, []), lambda: script["scope_paths"](text)):
        try:
            answers.append(sorted(set(read())))
        except (Refused, ValueError) as error:
            answers.append("refused")
    return tuple(map(str, answers))


def d11_twice():
    return scope_answers(["- `a.py`", "- `a.py`"])


def d11_dot():
    return scope_answers(["- `./a.py`"])


def d12():
    reason = "Refused: " + worker_receipts.SCOPE_MARK + "a, b.txt, c.txt"
    return (tuple(worker_receipts.scope_files(reason)), tuple(scope_amendment.refused_files(dict(receiptRefusal=dict(reason=reason)))))


def d16():
    owns = [{}, dict(stage="qa"), dict(governor="stop"), dict(held=True), dict(waitsOn=3), dict(waitsOnTasks=[4]),
            dict(waitsOnFiling=True), dict(gate="checks")]
    return tuple(tuple(read(own) for own in owns) for read in (stop_rulings.asks_owner, convergence.owner_asked))


def d17():
    # Every stage either park can stop at is a stage whose turns the stop rulings count.
    return (set(owner_stop.WORK) <= set(stop_rulings.STAGES), set(owner_park.WORK) <= set(stop_rulings.STAGES), True)


def d18():
    state = journal(turn("s", 1, "security", disposition="revision-required", finding="f"))
    return tuple(bool(found) for found in (owner_park.last_rejection(state, 1), convergence.latest_rejection(state, 1)))


def d19():
    return (stop_rulings.RULINGS, stop_rulings.CASES), (convergence.RULINGS, convergence.CASES)


def d20():
    """The turns left in a used-up stage after its owner resumes it: six QA turns, one of them refunded."""
    rows = [turn("q%d" % n, 1, "qa", disposition="revision-required", finding="f", settledAt=n) for n in range(6)]
    rows[0]["idleClosed"] = dict(toolOutage=True)
    def left(state):
        return 5 + dispatch.owner_turns(state, 1, "qa") + dispatch.refunded_turns(state, 1, "qa") - dispatch.turns_used(state, "1/qa")
    registered = journal(*copy.deepcopy(rows), tasks={"1": dict(stage="owner-decision", ownerDecision=dict(stage="qa", receipt="q5"))})
    owner_stop.resume(registered, 1, registered["tasks"]["1"])
    existing = journal(*copy.deepcopy(rows), migrationInventory={"1": dict(pr=2, head="h", ownerDecision=dict(pr=2, head="h"))})
    owner_park.resume_turns(existing, 1, existing["migrationInventory"]["1"])
    return left(registered), left(existing)


def d22():
    # The recheck a reservation took is read through one function by every reader that asks whether one is owed.
    return tuple("kept_recheck(" in inspect.getsource(read) for read in (workflow.owed_recheck, workflow.reviewed_head))


LIVE = "one side reads GitHub as it is now and the other a recorded observation: they differ by design between two observations"
ROWS = {
    "D1 a review receipt exists": ("agree", d1, None),
    "D2 what the lead may dispatch": ("agree", d2, None),
    "D3 a stage's budget is spent": ("differ", d3, "FINDING: for a stage missing from a frozen baseline exhausted_stages allows five "
                                     "turns where stage_turns (and so the dispatch) allows none: the Task is refused and never parked as spent"),
    "D4 a turn is not a turn": ("differ", d4, "FINDING: stop_rulings.ran counts a turn ended by a seat yield that dispatch.uncounted "
                                "and seat_yield.mark leave out, so a yield alone makes a stopped Task look changed"),
    "D5 someone else holds the next move": ("unfed", None, "the five readers answer for different owners (the lead's step, the seat, "
                                            "a refused hand-off, a park, the delivery review); no single input is one question to all"),
    "D6 the stage an existing PR needs": ("unfed", None, "team_status and needed_stage read measured pull-request state through "
                                          "several helpers each; not reduced to one input here"),
    "D7 base conflict": ("unfed", None, LIVE),
    "D8 QA is done on an existing PR": ("unfed", None, "the three readers take a journal action, the PR's ledger comment and a signed "
                                        "record: evidence from an older workflow has only the last two by design"),
    "D9 who holds a seat": ("differ", d9, "expected: occupied_issues and seat_held count the Task's slot, teamed_issues counts "
                            "teams with a lead; a Task whose lead ended keeps its slot until it is released"),
    "D10 unresolved review comments": ("unfed", None, LIVE),
    "D11 the plan's scope, a path named twice": ("agree", d11_twice, None),
    "D11 the plan's scope, a ./ path": ("differ", d11_dot, "FINDING: the plan reviewer's script accepts `./a.py` as a scope path and "
                                        "the process refuses the same plan (plans.extract_scope): an approved plan fails at its receipt"),
    "D12 files outside scope": ("agree", d12, None),
    "D13 scope of a stopped review's correction": ("unfed", None, "the receipt side reads a checkout's diff; the audit left it untraced"),
    "D14 Ready gates": ("unfed", None, LIVE),
    "D15 security already assigned": ("unfed", None, "the readers ask it of a launch, an admission and a completion packet built "
                                      "from live pull-request state"),
    "D16 a park asks the owner": ("agree", d16, None),
    "D17 work-stage sets": ("agree", d17, None),
    "D18 the stopping turn": ("differ", d18, "expected: an existing PR's park stops at a security rejection too; the review-loop "
                              "ruling of a registered Task looks only at conformance and QA, security has its own correction path"),
    "D19 Governor case bound": ("agree", d19, None),
    "D20 turns granted on resume": ("agree", d20, None),
    "D21 a pull request's Task": ("unfed", None, LIVE),
    "D22 a recheck is owed": ("agree", d22, None),
}


class DuplicatedFacts(unittest.TestCase):
    def test_every_audit_row_is_listed_with_its_reason(self):
        self.assertEqual({name.split()[0] for name in ROWS}, {"D%d" % number for number in range(1, 23)})
        for name, (kind, check, reason) in ROWS.items():
            with self.subTest(row=name):
                self.assertIn(kind, ("agree", "differ", "unfed"))
                self.assertEqual(bool(check), kind != "unfed")
                self.assertEqual(bool(reason), kind != "agree")

    def test_the_readers_of_a_fact_agree(self):
        for name, (kind, check, _) in ROWS.items():
            if kind == "agree":
                with self.subTest(row=name):
                    answers = check()
                    self.assertEqual(len(set(answers)), 1, answers)

    def test_a_known_difference_still_differs(self):
        for name, (kind, check, reason) in ROWS.items():
            if kind == "differ":
                with self.subTest(row=name):
                    answers = check()
                    self.assertGreater(len(set(answers)), 1, "the readers agree now: drop the reason. " + reason)


if __name__ == "__main__":
    unittest.main()
