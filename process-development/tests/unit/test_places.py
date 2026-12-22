import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
from unittest.mock import Mock, patch

from kit.runtime import places, tracker

BINDING = dict(slug="o/r", branch="main", root="/r", project=dict(train=dict(branchPrefix="train/")))
RECORD = '<!-- train-record v1\n{"included": [{"pr": 587}]}\n-->'


def pull(number, branch="issue-9-x", closes=(), **more):
    return dict(dict(number=number, headRefName=branch, headRefOid="h%d" % number, baseRefName="main", isDraft=False,
                     mergeable="MERGEABLE", closingIssuesReferences=[dict(number=n) for n in closes], body=""), **more)


def journal(**fields):
    lead = dict(status="acknowledged", epoch=3, issue=160)
    state = dict(epoch=3, tasks={"160": dict(stage="development"), "159": dict(stage="complete")},
                 actions=dict(lead=lead), issueTeams={"160": "lead"}, landedTasks={}, migrationInventory={},
                 repairQueue=dict(slot="s", routes=[]))
    state.update(fields)
    return state


def route(issue, pr, **more):
    return dict(dict(issue=issue, next="verify-existing-pr", pulls=[dict(pr=pr, head="h")]), **more)


class PlaceTests(unittest.TestCase):
    def test_a_pull_request_is_tied_to_its_task_by_the_journal_then_its_closing_issue_then_its_branch(self):
        state = journal(tasks={"7": dict(stage="qa", publication=dict(pr=1))}, migrationInventory={"8": dict(pr=2)},
                        repairQueue=dict(routes=[route(11, 3)]))
        self.assertEqual([places.task_of(state, pull(n)) for n in (1, 2, 3)], [7, 8, 11])
        self.assertEqual(places.task_of(state, pull(4, closes=[12])), 12)
        self.assertEqual(places.task_of(state, pull(5, "issue-447-terraform", closes=[1, 2])), 447)
        self.assertIsNone(places.task_of(state, pull(6, "dependabot/x")))

    def test_a_listed_train_member_that_owes_a_gate_is_held_off_the_train_with_the_reason(self):
        # As it stood for #440 on train #671: its security review was of an earlier base, so it owed one again.
        said = lambda state: places.line(next(row for row in places.places(
            BINDING, state, [pull(587, closes=[159]), pull(606, "train/2026-12-18-1330", body=RECORD, isDraft=True)], cap=3)
            if row["pr"] == 587))
        entry = dict(pr=587, head="h", next="resume-existing-pr", verifyCompletion=True)
        held = "Place: PR #587 (Task #159) train member: held off train #606, which lists it: %s; the train is assembled without it until that is settled"
        self.assertEqual(said(journal(tasks={}, migrationInventory={"159": entry})), held % "its completion is measured again")
        entry["completionCheck"] = dict(next="resolve-existing-pr-gates", failed=["security"], pr=587, head="h")
        self.assertEqual(said(journal(tasks={}, migrationInventory={"159": entry})), held % "its completion fails security")
        entry["completionCheck"] = dict(next="complete", status="Complete", pr=587, head="h")
        self.assertEqual(said(journal(tasks={}, migrationInventory={"159": entry})), "Place: PR #587 (Task #159) train member: rides train #606")
        self.assertEqual(said(journal(tasks={"159": dict(stage="verify-task-completion", completionCheck=dict(next="review-task-security"))})),
                         held % "its Task is at verify-task-completion")
        self.assertEqual(said(journal()), "Place: PR #587 (Task #159) train member: rides train #606")

    def test_each_open_pull_request_has_a_place_and_one_without_is_a_defect(self):
        state = journal(migrationInventory={"413": dict(pr=440, head="h", ownerDecision=dict(pr=440, head="h", reason="no change")),
                                            "421": dict(pr=438, head="h", slotWait=5)},
                        repairQueue=dict(routes=[route(413, 440), route(421, 438), route(446, 456)]))
        rows = [pull(438, closes=[421]), pull(440, closes=[413]), pull(454, "issue-447-x", closes=[447], mergeable="CONFLICTING"),
                pull(456, closes=[446]), pull(499, "dependabot/x"), pull(586, closes=[160]), pull(587, closes=[159]),
                pull(606, "train/2026-12-18-1330", body=RECORD, isDraft=True)]
        found = {row["pr"]: row for row in places.places(BINDING, state, rows, cap=3)}
        self.assertEqual({pr: row["place"] for pr, row in found.items()},
                         {438: "queued", 440: "parked", 454: "none", 456: "queued", 499: "outside", 586: "seated",
                          587: "train member", 606: "train"})
        self.assertEqual([pr for pr, row in found.items() if row["defect"]], [454])
        self.assertEqual((found[438]["position"], found[456]["position"]), (1, 2))
        self.assertEqual(places.line(found[454]), "Place defect: PR #454 (Task #447) has no place: in no queue: the journal has "
                         "no Task, no existing-PR record and no repair route for it; conflicts with main")
        self.assertEqual(places.line(found[456]), "Existing PR #456 (Task #446) waits: its turn in the repair queue has not come, position 2")
        self.assertEqual(places.line(found[606]), "Place: PR #606 train: draft train train/2026-12-18-1330 carrying #587")

    def test_a_draft_train_says_its_slot_and_is_a_defect_half_an_hour_past_it(self):
        from datetime import datetime, timezone
        binding = dict(BINDING, project=dict(train=dict(branchPrefix="train/", promotions=["01:30", "13:30"],
                                                         timeZone="America/New_York")))
        train = pull(630, "train/2026-12-19-0130", body=RECORD, isDraft=True)
        at = lambda text: datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()
        def said(state, when, row=train):
            found = places.places(binding, state, [row], now=at(when))[0]
            return places.line(found), found["defect"]
        slot = "o/r/train-promotion/2026-12-19T06:30:00+00:00"
        self.assertEqual(said(journal(), "2026-12-19T03:25:00"),
                         ("Place: PR #630 train: draft train train/2026-12-19-0130 carrying #587: it is promoted at its slot, "
                          "01:30 America/New_York (2026-12-19 06:30 UTC)", False))
        # inside the half hour its promotion is at work; past it, a train still a draft is a defect that says why
        running = journal(jobs={slot: dict(job="train-promotion", state="reserved", next="run-promotion-matrix")})
        self.assertEqual(said(running, "2026-12-19T06:50:00"),
                         ("Place: PR #630 train: draft train train/2026-12-19-0130 carrying #587: its slot, 01:30 America/New_York "
                          "(2026-12-19 06:30 UTC), has passed and its promotion is at run-promotion-matrix", False))
        late, defect = said(running, "2026-12-19T07:00:00")
        self.assertEqual((late.startswith("Place defect: PR #630 is a train not promoted: draft train"), defect), (True, True))
        ended = journal(jobs={slot: dict(job="train-promotion", state="complete", result="rejected-train")})
        self.assertIn("its promotion ended (rejected-train) and left it a draft", said(ended, "2026-12-19T08:00:00")[0])
        self.assertIn("no promotion has started for it", said(journal(), "2026-12-19T08:00:00")[0])
        # a branch that names no slot of this project is taken by no promotion; a promoted train waits for nothing
        self.assertEqual(said(journal(), "2026-12-19T03:25:00", pull(631, "train/2026-12-19-0200", body=RECORD, isDraft=True))[1], True)
        # a promotion run ahead of its schedule renames its train for its minute: that minute's record is its place
        early = journal(jobs={"o/r/train-promotion/2026-12-19T07:00:00+00:00": dict(job="train-promotion", state="reserved", next="run-promotion-matrix")})
        self.assertIn("its promotion is at run-promotion-matrix",
                      said(early, "2026-12-19T07:40:00", pull(631, "train/2026-12-19-0200", body=RECORD, isDraft=True))[0])
        self.assertEqual(said(journal(), "2026-12-19T08:00:00", pull(630, "train/2026-12-19-0130", body=RECORD, isDraft=False)),
                         ("Place: PR #630 train: promoted train train/2026-12-19-0130 carrying #587", False))

    def test_a_tracked_task_is_seated_delivered_parked_or_a_defect_when_no_team_holds_it(self):
        state = journal(tasks={"160": dict(stage="development"), "159": dict(stage="complete"),
                               "157": dict(stage="owner-decision", ownerDecision=dict(reason="a Question")),
                               "158": dict(stage="verify-task-completion"), "161": dict(stage="qa")})
        self.assertEqual(places.task_place(state, 159)[1], "Task complete: waits for its delivery review")
        self.assertEqual([places.task_place(state, n)[0] for n in (160, 159, 157, 158, 161)],
                         ["seated", "delivered", "parked", "process", "none"])
        self.assertIn("no team seated", places.task_place(state, 161)[1])
        self.assertEqual(places.task_place(journal(landedTasks={"160": {}}), 160)[0], "landed")
        with self.subTest("a park the Governor or the process decides does not wait for the owner"):
            parked = dict(pr=440, head="h", ownerDecision=dict(pr=440, head="h", governor="stop", reason="it stopped, and the Governor decides"))
            self.assertEqual(places.task_place(journal(migrationInventory={"413": parked}), 413)[1],
                             "waits for the process, not the owner: it stopped, and the Governor decides")
            gate = dict(stage="owner-decision", ownerDecision=dict(process=True, gate=True, reason="the process holds its delivery gate"))
            self.assertEqual(places.task_place(journal(tasks={"160": gate}), 160)[1],
                             "waits for the process, not the owner: the process holds its delivery gate")

    def test_an_open_governor_case_nobody_answers_for_an_hour_is_a_defect_line(self):
        from kit.runtime import stop_rulings
        out = lambda at: dict(stage="stop", case="stop/task/r/0", at=at, reason=stop_rulings.OUTAGE, outage=True)
        own = dict(governor="stop", reason="it stopped, and the Governor decides how it goes on")
        task = dict(stage="owner-decision", ownerDecision=own, governorRulings=[out(1000), out(1600), out(2200)])
        state = journal(tasks={"160": task})
        self.assertEqual(stop_rulings.out_since(task), 1000)
        self.assertEqual([places.governor_out(state, 160, now) for now in (1000 + 3599, 1000 + 3600)], [False, True])
        row = dict(pr=None, issue=160, place="parked", detail=places.task_place(state, 160)[1], position=None, defect=True)
        self.assertEqual(places.line(row), "Place defect: Task #160 has an open Governor case and the Governor's provider has not "
                         "answered for over an hour; it is asked again every ten minutes and nobody else is asked: waits for the "
                         "process, not the owner: it stopped, and the Governor decides how it goes on")
        # An answer of any kind ends the outage, and a hold for repair is no open case.
        task["governorRulings"].append(dict(stage="stop", case="stop/task/r/0", at=2800, reason="the Governor returned no ruling"))
        self.assertIsNone(stop_rulings.out_since(task))
        self.assertIsNone(stop_rulings.out_since(dict(task, governorRulings=[out(1000)], ownerDecision=dict(own, defect=True))))
        self.assertFalse(places.governor_out(state, 160, 99999))

    def test_a_queued_pull_request_says_why_it_has_no_team(self):
        full = places.queue_reason(journal(), route(446, 456), 2, {160, 412})
        self.assertEqual(full, "every team slot is taken (2 of 2: #160, #412)")
        answered = route(446, 456, selection=dict(next="route-owner-decision", reason="criteria missing"))
        self.assertEqual(places.queue_reason(journal(), answered, 3, {160}), "selection answered route-owner-decision (criteria missing)")
        self.assertEqual(places.queue_reason(journal(), route(446, 456), 3, {160}), "its turn in the repair queue has not come")

    def test_only_a_changed_place_is_said_and_a_moved_position_alone_is_not(self):
        row = dict(pr=456, issue=446, place="queued", detail="its turn", position=2, defect=False)
        said = {}
        self.assertEqual(places.changed([row], said), ["Existing PR #456 (Task #446) waits: its turn, position 2"])
        self.assertEqual(places.changed([dict(row, position=1)], said), [])
        self.assertEqual(places.changed([dict(row, place="seated", detail="its team is at qa")], said),
                         ["Place: PR #456 (Task #446) seated: its team is at qa"])
        self.assertEqual(places.changed([], said), ["Place: PR #456 is no longer open"])
        self.assertEqual(said, {})


class ReadyTests(unittest.TestCase):
    BUILD = "o/r/train-build/2026-12-18T%s:17:00+00:00"
    APPROVED = 1797599025  # 2026-12-18 13:03:45 UTC

    def state(self, **jobs):
        review = dict(issue=412, stage="delivery-review", status="settled", disposition="approved", pr=442, head="h",
                      settledAt=self.APPROVED)
        return journal(actions=dict(review=review), issueTeams={}, tasks={},
                       migrationInventory={"412": dict(pr=442, head="h", next="resume-existing-pr",
                                                       completionCheck=dict(pr=442, head="h", status="Complete"))},
                       jobs={self.BUILD % hour: dict(dict(job="train-build", state="complete"), **job)
                             for hour, job in dict({"12": {}}, **jobs).items()})

    def setUp(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        patcher = patch.object(places, "now", lambda: datetime(2026, 12, 18, 12, 40, tzinfo=timezone.utc))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_approved_pull_request_waits_for_the_next_train_build(self):
        self.assertEqual(places.task_place(self.state(), 412),
                         ("ready", "Ready: waits for the next train build (13:17 UTC)", None))
        other_head = self.state()
        other_head["actions"]["review"]["head"] = "older"
        self.assertEqual(places.task_place(other_head, 412)[0], "delivered")
        self.assertIsNone(places.ready_place(other_head, 412, 442, "h"))

    def test_a_build_after_the_approval_took_it_or_left_it_out_with_a_reason(self):
        left = self.state(**{"13": dict(excluded=[dict(issue=412, pr=442, reason="unresolved-review-comments")])})
        self.assertEqual(places.ready_place(left, 412, 442, "h")[:2],
                         ("ready", "Ready: left out of the 13:17 UTC train build (unresolved-review-comments)"))
        # A reason the completion check clears names the step the process takes; an existing pull request whose
        # board status is Ready (not Complete) at its head is as delivered as one that is Complete.
        moved = self.state(**{"13": dict(excluded=[dict(issue=412, pr=442, reason="head-moved")])})
        moved["migrationInventory"]["412"]["completionCheck"]["status"] = "Ready"
        self.assertEqual(places.ready_place(moved, 412, 442, "h")[1], "Ready: left out of the 13:17 UTC train build (head-moved); its head moved "
                         "after Ready: the process returns it to Complete for its delivery review")
        taken = self.state(**{"13": dict(candidates=[dict(pr=442)], result="verified-draft")})
        self.assertEqual(places.ready_place(taken, 412, 442, "h")[1], "Ready: the 13:17 UTC train build took it (verified-draft)")
        reading = self.state(**{"13": dict(state="reserved")})
        self.assertEqual(places.ready_place(reading, 412, 442, "h")[1], "Ready: the 13:17 UTC train build is reading the board")

    def test_ready_past_a_build_that_neither_took_it_nor_said_why_is_a_defect(self):
        missed = self.state(**{"13": dict(candidates=[dict(pr=587)], excluded=[])})
        place, detail, _ = places.task_place(missed, 412)
        self.assertEqual(place, "none")
        self.assertEqual(detail, "Ready, and the 13:17 UTC train build neither took it nor recorded why it was left out")
        tracked = dict(missed, tasks={"412": dict(stage="complete", publication=dict(pr=442, head="h"))}, migrationInventory={})
        self.assertEqual(places.task_place(tracked, 412)[0], "none")

    def test_the_next_build_is_the_one_the_scheduler_runs_under_the_owners_schedule_and_after_a_manual_build(self):
        train = dict(branchPrefix="train/", promotions=["01:30", "13:30"], timeZone="UTC")
        binding = lambda minutes: dict(BINDING, root="/nonexistent", project=dict(  # noqa: E731
            train=train, schedules=dict(jobs={"train-build": dict(minutes=minutes)})))
        row = pull(442, closes=[412])
        said = lambda state, minutes: places.places(binding(minutes), state, [row])[0]["detail"]  # noqa: E731
        # The owner set the build to minute 42: the last build (12:17) is no clock for the next one.
        self.assertEqual(said(self.state(), [42]), "Ready: waits for the next train build (12:42 UTC)")
        # The default schedule is minute 17 of every hour.
        self.assertEqual(said(self.state(), [17]), "Ready: waits for the next train build (13:17 UTC)")
        # A manual build at an odd minute does not move the schedule.
        manual = self.state()
        manual["jobs"]["o/r/train-build/2026-12-18T12:35:00+00:00"] = dict(job="train-build", state="complete")
        self.assertEqual(said(manual, [17]), "Ready: waits for the next train build (13:17 UTC)")


class LaneTests(unittest.TestCase):
    QUEUE = dict(iteration="mvp1", issues=[dict(issue=413, status="Not Ready", iteration="mvp1", closingPulls=dict(totalCount=1)),
                                           dict(issue=447, status="Not Ready", iteration="s2", closingPulls=dict(totalCount=1)),
                                           dict(issue=339, status="Todo", iteration="mvp1"),
                                           dict(issue=600, status="Todo", iteration="mvp2")])

    def test_returned_work_with_a_pull_request_and_the_working_iteration_are_kept_ready(self):
        self.assertEqual(places.lane_targets(self.QUEUE, set()), [413, 447, 339])
        self.assertEqual(places.lane_targets(self.QUEUE, {413}), [447, 339])

    def test_a_missing_lane_is_written_once_per_task_without_a_team(self):
        assign = Mock(side_effect=[True, False, OSError("gh")])
        said, done = [], set()
        self.assertEqual(places.keep_lanes("/r", [447, 339, 340], done, assign=assign, log=said.append), [447])
        self.assertEqual(done, {447, 339})
        self.assertEqual(said, ["Task #447 had no Lane line: the process set the default lane and told the program manager",
                                "Lane check pending for Task #340: gh"])
        again = Mock(return_value=False)
        places.keep_lanes("/r", [447, 339, 340], done, assign=again, log=said.append)
        again.assert_called_once_with("/r", 340)

    def test_the_audit_says_places_and_keeps_lanes_on_each_pass(self):
        state = journal(owner=dict(machine="m"), project="o/r", repairQueue=dict(routes=[route(447, 454)]))
        audit = places.PlaceAudit(dict(machine="m", worktree="/r"), Mock(read=Mock(return_value=(1, state))), lambda: True,
                                  lambda: (3, set()))
        assign = Mock(return_value=True)
        binding = dict(BINDING, project=dict(BINDING["project"], tracker=dict(kind="github-project")))
        with patch("kit.runtime.config.project_binding", return_value=binding), patch("sys.stderr") as err:
            audit.sweep(queue=lambda: self.QUEUE, pulls=lambda _: [pull(454, closes=[447])], assign=assign)
            audit.sweep(queue=lambda: self.QUEUE, pulls=lambda _: [pull(454, closes=[447])], assign=assign)
        text = "".join(str(call.args[0]) for call in err.write.call_args_list)
        self.assertEqual(text.count("Existing PR #454 (Task #447) waits"), 1)
        self.assertEqual([call.args[1] for call in assign.call_args_list], [413, 447, 339])


class CarriedTests(unittest.TestCase):
    def test_returned_work_with_an_open_pull_request_is_queued_from_any_iteration(self):
        def issue(state="OPEN", kind="Task", pulls=("OPEN",)):
            return dict(state=state, issueType=dict(name=kind), closedByPullRequestsReferences=dict(nodes=[dict(state=s) for s in pulls]))
        self.assertTrue(tracker.open_pull_adrift(issue(), "Not Ready"))
        for row, status in ((issue(), "Todo"), (issue(pulls=("MERGED",)), "Not Ready"), (issue(pulls=()), "Not Ready"),
                            (issue(state="CLOSED"), "Not Ready"), (issue(kind="Requirement"), "Not Ready")):
            self.assertFalse(tracker.open_pull_adrift(row, status))


if __name__ == "__main__":
    unittest.main()
