"""A Task whose development waits for another Task's files is given no seat at all until those files are free."""
import io
from contextlib import redirect_stderr
from unittest.mock import patch

from kit.runtime import bootstrap
from kit.runtime.dispatch import Refused
from kit.runtime.seat_yield import no_team_reason
from kit.runtime.workflow import begin_task
from test_bootstrap_branches import BootstrapFixture


class FilesTakeNoSeat(BootstrapFixture):
    def setUp(self):
        super().setUp()
        state = self.store.state
        for issue in (366, 433):
            begin_task(state, issue, ["Deliver"])
            state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, stage="development", active=None,
                                              resources=dict(files=["infra/main.tf"], sql=False, heavy=False))
        state["tasks"]["366"]["launchAdmission"] = dict(writeFiles=["infra/main.tf"], hotFiles=[])
        state["tasks"]["433"]["slotWait"] = 100
        # The holder WRITES the file now (a development turn is out): only a writer holds files against another Task.
        state["actions"]["dev366"] = dict(id="dev366", issue=366, stage="development", status="acknowledged", epoch=1)

    def test_a_task_that_would_wait_for_a_holder_s_files_is_not_queued_nor_assigned_a_lead(self):
        state = self.store.state
        self.assertIn("files another Task edits", no_team_reason(state, 433))
        with self.assertRaisesRegex(Refused, "takes no seat"):
            self.channel.assign_team(433, state)

    def test_it_takes_its_place_in_the_queue_the_moment_the_holder_lets_go(self):
        state = self.store.state
        state["tasks"]["366"]["slotWait"] = 150            # the holder released its claim
        state["actions"]["dev366"]["status"] = "settled"   # its turn ended: it writes nothing now
        self.assertIsNone(no_team_reason(state, 433))

    def test_a_pass_never_picks_a_task_that_takes_no_seat_and_logs_nothing_about_it(self):
        state = self.store.state
        state["tasks"]["433"]["stage"] = "owner-decision"
        with patch.object(bootstrap, "recovery_owns_stage", return_value=False), redirect_stderr(io.StringIO()) as said:
            self.start(clock=lambda: 200)
        self.channel.dispatch.assert_not_called()
        self.assertNotIn("takes no seat", said.getvalue())


class NoSeatRefusal(BootstrapFixture):
    def test_a_pass_that_meets_twenty_picks_without_a_seat_to_give_does_not_end_in_a_refusal(self):
        from kit.runtime.dispatch import NoSeat
        picks = iter(range(1, 26))
        def select(*a, **k):
            number = next(picks, None)
            return dict(next="dispatch", issue=number) if number else dict(next="no-eligible-task")
        self.channel.select.side_effect = select
        self.channel.dispatch.side_effect = NoSeat("the pull request takes no seat: the Task is at owner-decision, which no team works")
        with redirect_stderr(io.StringIO()) as said:
            cycle = self.start()
        self.assertNotIn("takes no seat", said.getvalue())
        self.assertIn("action", cycle)
