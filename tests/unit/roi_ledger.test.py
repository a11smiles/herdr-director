import importlib.util
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("roi_ledger", Path(__file__).resolve().parents[2] / "director/bin/roi-ledger.py")
ledger = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ledger)


class LedgerRefresh(unittest.TestCase):
    def test_partial_history_survives_backfill_and_a_later_collection_gap(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work) / "ledger"
            directory.mkdir()
            day = "2026-12-01"
            row = dict(harness="codex", session="archived", day=day)
            path = directory / (day + ".jsonl")
            path.write_text(json.dumps(row) + "\n")
            windows = []

            def collect(args, **_):
                target = args[3]  # after `bash collector --out-dir`
                windows.append(args[5])
                (target / ".index.json").write_text("{}")
                (target / path.name).write_text(json.dumps(dict(row, session="recovered")) + "\n")

            first = date(2026, 11, 1)
            with patch.object(ledger.subprocess, "run", side_effect=collect):
                ledger.refresh("collector", directory, first, date(2026, 12, 4))
                ledger.refresh("collector", directory, first, date(2026, 12, 9))
            self.assertEqual(windows, ["2026-11-01", "2026-12-04"])
            self.assertEqual([json.loads(line)["session"] for line in path.read_text().splitlines()],
                             ["archived", "recovered"])


if __name__ == "__main__":
    unittest.main()
