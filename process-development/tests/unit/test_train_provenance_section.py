import unittest

from kit.runtime.train_report import END, START, Refused, rendered_body


class TrainProvenanceSectionTests(unittest.TestCase):
    packet = {
        "started": "2026-12-07T10:00:00Z", "ended": "2026-12-07T10:01:00Z",
        "report": {"counts": {"VERIFIED": 2, "FAILED": 0, "UNVERIFIABLE": 1},
                   "exit": 0, "claims": [{"id": "C1", "text": "Migrates both consumers."}]},
    }
    assessment = {"manual": [{"claim": 1, "outcome": "found", "source": "Verified in PR 7."}],
                  "candidates": []}

    def test_records_summary_manual_check_and_utc_window_in_the_train_description(self):
        body = rendered_body("Release notes", self.packet, self.assessment)
        self.assertTrue(body.startswith("Release notes\n\n" + START))
        for line in ("### Provenance check", "2 verified, 0 failed, 1 unverifiable",
                     "C1 Migrates both consumers. — found: Verified in PR 7.",
                     "Started 2026-12-07T10:00:00Z", "Ended 2026-12-07T10:01:00Z"):
            self.assertIn(line, body.splitlines())

    def test_refresh_replaces_only_the_existing_report(self):
        body = "Before\n" + START + "\nold evidence\n" + END + "\nAfter"
        updated = rendered_body(body, self.packet, self.assessment)
        self.assertNotIn("old evidence", updated)
        self.assertEqual(updated.split(START)[0], "Before\n")
        self.assertEqual(updated.split(END)[1], "\nAfter")
        self.assertEqual(rendered_body(updated, self.packet, self.assessment), updated)

    def test_ambiguous_markers_refuse_to_overwrite_the_description(self):
        for existing in (START, END, END + START, START + END + START):
            with self.subTest(existing=existing), self.assertRaisesRegex(Refused, "ambiguous"):
                rendered_body(existing, self.packet, self.assessment)
