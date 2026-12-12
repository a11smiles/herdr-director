import datetime
import json
from pathlib import Path
import unittest
from kit.runtime.scheduler import due


class SchedulerTests(unittest.TestCase):
    def jobs(self, stamp, **kwargs):
        return due(
            "r",
            datetime.datetime.fromisoformat(stamp),
            schedules=json.loads((Path(__file__).resolve().parents[2] /
                                  "integration/multipli/.process/project/schedules.json").read_text()),
            **kwargs,
        )

    def test_paused_train_and_separate_session_timers(self):
        self.assertEqual(
            self.jobs("2026-12-02T18:17:00+00:00", train_enabled=False), []
        )
        result = self.jobs(
            "2026-12-02T18:17:00+00:00", train_enabled=True, session_timers=True
        )
        self.assertEqual([r[0] for r in result], ["train-build", "progress"])
        self.assertNotEqual(result[0][1], result[1][1])

    def test_promote_only_once_on_fall_back(self):
        self.assertEqual(
            len(self.jobs("2026-11-01T05:30:00+00:00", train_enabled=True)), 1
        )
        self.assertEqual(self.jobs("2026-11-01T06:30:00+00:00", train_enabled=True), [])
        self.assertEqual(
            len(self.jobs("2026-11-01T18:30:00+00:00", train_enabled=True)), 1
        )
        other = json.loads((Path(__file__).resolve().parents[1]/"fixtures/schedules.json").read_bytes())
        for case in other["instants"]:
            jobs = due("second",datetime.datetime.fromisoformat(case["utc"]),schedules=other["policy"],train_enabled=True)
            self.assertEqual([name for name,_ in jobs],case["jobs"])

    def test_slot_identity_idempotent(self):
        a = self.jobs("2026-12-02T18:00:00+00:00", train_enabled=True)
        self.assertEqual(a, self.jobs("2026-12-02T13:00:55-05:00", train_enabled=True))
        with self.assertRaises(ValueError):
            self.jobs("2026-12-02T13:00:00", train_enabled=True)
