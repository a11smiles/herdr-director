"""One fact, one answer: the facts the gate audit found computed in more than one place (its section 6, D1-D22).

Each row feeds the input the audit names to the functions that compute the fact and records what each says.
"agree": they must say the same. "differ": they are known to say different things, with the written reason; the row
fails when they come to agree, so the reason is removed with the difference. "unfed": the row cannot be fed in a
unit test, with the reason."""
import copy
import inspect
import runpy
import unittest
import unittest.mock
from pathlib import Path

import kit
from kit.runtime import (broker, convergence, delivery_review, director, dispatch, issue_team, migration_completion, owner_park, owner_stop, places,
                         plans, review_repair, review_threads, reviewer_launch, reviews, scope_amendment, seat_yield,
                         stop_rulings, task_completion, task_security, worker_receipts, workflow)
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


def d5():
    """A turn of this issue that is out: the lead has no step while a worker or the process holds it, and its seat
    counts as held elsewhere. A turn whose receipt was refused is the lead's own step."""
    answers = []
    for stage in ("qa", "security", "governor", "delivery-review", "development"):
        for refusal in ({}, dict(receiptRefusal=dict(reason="Refused: no", count=1, at=1))):
            lead = dict(turn("l", 1, "issue-team"), status="acknowledged", disposition=None, terminal="t1")
            out = dict(turn("w", 1, stage), status="launched", disposition=None, terminal="t2", **refusal)
            state = journal(lead, out, tasks={"1": dict(stage=stage)}, issueTeams={"1": "l"})
            answers.append((issue_team.owed_step(None, state, lead) is None) == seat_yield.held_elsewhere(state, lead))
    return tuple(answers) + (True,)


def existing(**more):
    return dict(dict(pr=2, head="h", next="resume-existing-pr", row=dict(issue=1), delivery=dict(missingQa=[1], qaWithoutExactHead=[])),
                **more)


def d6():
    """The stage of an existing pull request, for the lead's status and for the park of a used-up stage."""
    approved = turn("q", 1, "qa", existingPr=2, inputHead="h")
    cases = [(existing(delivery=dict(mergeable="CONFLICTING", missingQa=[1], qaWithoutExactHead=[])), ()),
             (existing(planGate=dict(approved=True, scope=["a"], conforms=False)), (approved,)),
             (existing(), ()), (existing(), (approved,))]
    answers = []
    for entry, rows in cases:
        state = journal(*rows, migrationInventory={"1": entry})
        stage, _ = issue_team.existing_stage(state, 1, entry)
        answers.append((stage if stage in owner_park.WORK else None) == owner_park.needed_stage(state, 1, entry))
    return tuple(answers) + (True, "existing_stage(" in inspect.getsource(owner_park.needed_stage)
                             and "existing_stage(" in inspect.getsource(issue_team.team_status))


def d8():
    """QA verified by the Task's own ledger on the exact head, with no QA turn in the journal: the dispatch answers
    "verified", so the lead's status, the park and the re-measurement must all read QA as done."""
    entry = existing(delivery=dict(missingQa=[], qaWithoutExactHead=[]))
    state = journal(migrationInventory={"1": entry})
    measured = []
    migration_completion.remeasure_approved({}, None, {}, dict(state, epoch=1), lambda: True, clock=lambda: 10 ** 9,
                                            refresh=lambda cfg, store, binding, qa, enabled: measured.append(qa["inputHead"]))
    stage, _ = issue_team.existing_stage(state, 1, entry)
    return (stage != "qa", owner_park.needed_stage(state, 1, entry) != "qa", measured == ["h"],
            "qa=\"verified\"" in inspect.getsource(reviewer_launch.delegate_existing_qa))


def d10():
    """The comments recorded for a pull request belong to one head: no reader takes them for another."""
    state = journal(reviewThreads={"2": dict(head="old", threads=[dict(thread="T", author="a")])})
    entry = existing()
    return (review_threads.recorded(state, 2, "h") == [], not review_repair.owed_threads(state, 1, entry),
            "recorded(state,own[\"pr\"],own[\"head\"])" in inspect.getsource(stop_rulings.case))


def d13():
    # The receipt that admits a corrected head and the stopped review that judges its diff read one scope.
    return tuple("handoff_scope(" in inspect.getsource(read) for read in (worker_receipts.verify_worker_head, reviews.stopped_review_case))


def d14():
    """A draft pull request with every other gate passed: the completion measures it as a failed gate, as the
    delivery review refuses to say Ready on it."""
    packet = dict(pull=dict(checkRollup="SUCCESS", pendingChecks=[], failedChecks=[], unresolved=[], mergeable="MERGEABLE",
                            reviewedHead=True, draft=True, state="OPEN"),
                  provenance=dict(exit=0), task=dict(criterionProblems=[]), metadata=dict(current=True, valid=True),
                  qaGate=dict(required=False), trunk=dict(required=False), exemptions=dict(required=False))
    return ("draft" in task_completion.failed_completion_gates(packet), "pr[\"draft\"]" in inspect.getsource(delivery_review.verify_assessment),
            task_completion.failed_completion_gates(dict(packet, pull=dict(packet["pull"], draft=False))) == [])


def d15():
    """A security launch that never reached a reviewer is no assignment of the head: the launch starts another and
    the admission lets it in."""
    gone = turn("s", 1, "security", disposition="not-delivered", head="h", reviewBase="b", cause="security/one")
    state = journal(gone, tasks={"1": dict(stage="verify-task-completion", active=None, completionCheck=dict(next="review-task-security"),
                                           publication=dict(pr=2, head="h"))})
    refused = False
    try:
        with unittest.mock.patch.object(task_security, "reserve", lambda *a, **k: dict(evidence="two")):
            task_security.admit_security(state, 1, "security", "security/two", 1, packet=dict(pr=2, head="h", base="b", issue=1), evidence="two")
    except Refused:
        refused = True
    return (task_security.assigned(state, 1, "h", "b") == [], not refused,
            "assigned(state,coaching_slot or issue,head,reviewed_base)" in inspect.getsource(reviewer_launch))


def d21():
    route = dict(issue=1, next="verify-existing-pr", trainRejection=dict(drop=dict(pr=2, head="h", files=["a"])), pulls=[dict(pr=2)])
    state = journal(tasks={"1": dict(stage="complete", publication=dict(pr=2, head="h"))}, repairQueue=dict(epoch=1, routes=[route]))
    return (places.task_of(state, dict(number=2)) == 1,
            bool(review_repair.rejection_for_assignment(state, dict(state["migrationInventory"].get("1", {}), issue=1))))


def scope_answers(lines):
    text = "## Scope\n" + "\n".join(lines) + "\n"
    script = runpy.run_path(str(Path(list(kit.__path__)[0]) / "scripts/plan_review.py"))
    answers = []
    for read in (lambda: plans.extract_scope(text, []), lambda: script["scope_paths"](text)):
        try:
            answers.append(sorted(set(read())))
        except Exception as error:  # the script raises its own Refused
            answers.append("refused")
    return tuple(map(str, answers))


def d11_twice():
    return scope_answers(["- `a.py`", "- `a.py`"])


def d11_dot():
    spellings = ("./a.py", "a//b.py", "a/./b.py", ".git/x", "a/.GIT/x", ".", "a/", "/a.py", "../a.py", " a.py", "a b.py", "a.py")
    return tuple(len(set(scope_answers(["- `%s`" % name]))) == 1 for name in spellings) + (True,)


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
    "D3 a stage's budget is spent": ("agree", d3, None),
    "D4 a turn is not a turn": ("agree", d4, None),
    "D5 someone else holds the next move": ("agree", d5, None),
    "D6 the stage an existing PR needs": ("agree", d6, None),
    "D7 base conflict": ("unfed", None, "read against the code: issue_team.base_conflict reads the recorded observation, "
                         "review_repair.existing_base_conflict measures the merge at dispatch; " + LIVE),
    "D8 QA is done on an existing PR": ("agree", d8, None),
    "D9 who holds a seat": ("differ", d9, "expected: occupied_issues and seat_held count the Task's slot, teamed_issues counts "
                            "teams with a lead; a Task whose lead ended keeps its slot until it is released"),
    "D10 unresolved review comments": ("agree", d10, None),
    "D11 the plan's scope, a path named twice": ("agree", d11_twice, None),
    "D11 the plan's scope, a path the process refuses": ("agree", d11_dot, None),
    "D12 files outside scope": ("agree", d12, None),
    "D13 scope of a stopped review's correction": ("agree", d13, None),
    "D14 Ready gates": ("agree", d14, None),
    "D15 security already assigned": ("agree", d15, None),
    "D16 a park asks the owner": ("agree", d16, None),
    "D17 work-stage sets": ("agree", d17, None),
    "D18 the stopping turn": ("differ", d18, "expected: an existing PR's park stops at a security rejection too; the review-loop "
                              "ruling of a registered Task looks only at conformance and QA, security has its own correction path"),
    "D19 Governor case bound": ("agree", d19, None),
    "D20 turns granted on resume": ("agree", d20, None),
    "D21 a pull request's Task": ("differ", d21, "expected: places.task_of names the Task of any pull request; the train repair "
                                  "route (review_repair.rejection_for_assignment, admit_repair) is for an existing pull request "
                                  "only. A registered Task's pull request a train left out is corrected through its own "
                                  "mergeable gate (gate_findings.OWNERS)"),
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
