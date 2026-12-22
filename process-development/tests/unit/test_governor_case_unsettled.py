"""A Governor case that cannot be tried again because another Governor case of the Task is unsettled waits, and the wait is
seen: said once in the log for each (Task, blocking case), and after 30 minutes of that same wait listed by the wait-fault
check as `governor-case-unsettled` with the blocking case, until the other case settles. Nothing is launched or settled."""
import runtime_loaded  # noqa: F401
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, foresee, governor, wait_faults
from kit.runtime.dispatch import acknowledge, reserve, settle
from test_comment_rounds import BINDING
from test_governor_outage_bound import OutageFixture

MIN = 60


class UnsettledCaseTests(OutageFixture):
    def setUp(self):
        super().setUp()
        getattr(governor, "TOLD", set()).clear()

    def blocked(self, passes, log):
        """The provider is down for five tries; then another Governor case of the Task is reserved and not settled, and the
        try again of the first is refused for it on each of `passes` passes an hour apart."""
        self.start()
        asked = []

        def down(packet):
            asked.append(1)
            raise subprocess.TimeoutExpired(["governor"], 120)

        other, left = None, passes
        with patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), redirect_stderr(log):
            for turn in range(40):
                if len(asked) == 5 and other is None:
                    other = reserve(self.store.state, 1, "governor", "other", 1, new_governor_measurement=True)["id"]
                if other is not None:
                    if left == 0:
                        break
                    left -= 1
                _, state = self.store.read()
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), down, clock=lambda turn=turn: 10 ** 6 + 3600 * turn,
                                    binding=lambda cfg: BINDING)
        return other, len(asked)

    def test_five_refused_passes_say_it_once(self):
        log = io.StringIO()
        other, asked = self.blocked(5, log)
        self.assertEqual(asked, 5)
        said = [line for line in log.getvalue().splitlines() if "waits for its earlier case" in line]
        self.assertEqual(said, ["Governor case for Task #1 waits for its earlier case %s to settle" % other])

    def test_the_wait_is_a_fault_after_thirty_minutes_and_clears_when_the_other_case_settles(self):
        other, _ = self.blocked(3, io.StringIO())
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_view = Mock()
        self.state_view.read.return_value = ("tip", self.store.state)
        cfg = dict(machine="m", witness=str(Path(folder.name) / "journal.json"))
        self.store.state["owner"] = dict(machine="m")
        lines, clock = [], [0]
        service = wait_faults.WaitFaults(cfg, self.state_view, lambda: True, wall=lambda: clock[0], cap=lambda: 3, out=lines.append)

        def sweep(minutes):
            clock[0] = minutes * MIN
            before = len(lines)
            with patch.object(foresee, "waiting", return_value=[]):
                service.run()
            return lines[before:]

        self.assertEqual(sweep(0), [])
        self.assertEqual(sweep(29), [])
        said = sweep(31)
        self.assertEqual(len(said), 1, said)
        self.assertIn(other, said[0])
        found = [f for f in wait_faults.faults(self.store.state, [], 31 * MIN, 3, service.seen, {}) if f["kind"] == "governor-case-unsettled"]
        self.assertEqual([(f["issue"], f["bound"]) for f in found], [(1, 30)])
        acknowledge(self.store.state, other, 1, "g")
        settle(self.store.state, other, 1, "approved")
        cleared = sweep(32)
        self.assertEqual(len(cleared), 1, cleared)
        self.assertTrue(cleared[0].startswith("Wait fault cleared"))
