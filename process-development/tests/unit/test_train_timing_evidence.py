import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.promotion_record import row_timings


class TrainTimingEvidenceTests(unittest.TestCase):
    start = "2026-12-09T09:00:00-05:00"
    end = "2026-12-09T14:01:30+00:00"

    def row(self, name, start, end):
        return f"| {name} | {start} | {end} | done | 1 | worker |"

    def test_duration_uses_the_selected_matrix_row_and_both_clock_offsets(self):
        chosen = self.row("build", self.start, self.end)
        other = self.row("lint", self.start, self.end)
        report = "\n".join(["## Row timing", chosen, other, "## Historical timings", chosen])
        self.assertEqual(row_timings(report, ["build"]),
                         {"build": {"start": self.start, "end": self.end, "seconds": 90}})

    def test_two_timings_for_one_row_cannot_supply_an_estimate(self):
        row = self.row("build", self.start, self.end)
        with self.assertRaisesRegex(Refused, "duplicate"):
            row_timings("\n".join(["## Row timing", row, row]), ["build"])

    def test_unzoned_or_negative_elapsed_times_cannot_supply_an_estimate(self):
        for start, end in [("2026-12-09T09:00:00", self.end), (self.end, self.start)]:
            with self.subTest(start=start, end=end), self.assertRaisesRegex(Refused, "invalid"):
                row_timings("## Row timing\n" + self.row("build", start, end), ["build"])
