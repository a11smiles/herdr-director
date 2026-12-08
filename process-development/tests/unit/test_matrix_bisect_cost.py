import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime import train_bisect


class MatrixBisectCostTests(unittest.TestCase):
    def test_entry_reads_only_exact_head_selected_row_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            record=root/"record.json"
            record.write_text(json.dumps({"included":[{}, {}, {}],"matrix":None,"head":"a"*40}))
            report=root/"evidence.md"
            report.write_text("# QA matrix\n\nPR 2 at head "+"a"*40+".\n\n## Row timing\n\n"+
                              "| selected | 2026-01-01T03:00:00+00:00 | 2026-01-01T03:01:30+00:00 | 0 | 1.5 | FAIL |\n"+
                              "| skip | unknown | unknown | unknown | unknown | SKIP |\n")
            command=[Path(train_bisect.__file__).resolve().parents[1]/"scripts/train-bisect",
                     "--project",root/"unregistered","--record",record,"--evidence",report,
                     "--rows","selected","--dry-run"]
            result=subprocess.run(command,capture_output=True,text=True)
            self.assertEqual((result.returncode,result.stdout,result.stderr),
                             (0,"At most 2 row runs for this bisection; estimated 3.00 minutes.\n",""))
            record.write_text(json.dumps({"included":[{}],"matrix":None,"head":"b"*40}))
            result=subprocess.run(command,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("different head",result.stderr)

    def test_estimate_is_flushed_before_execution_and_dry_run_executes_zero_rows(self):
        record={"included":[{"pr":n} for n in range(1,6)],
                "matrix":[{"id":"fast","seconds":30},{"id":"slow","seconds":90}]}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"record.json"
            path.write_text(json.dumps(record))
            for dry in (True,False):
                with self.subTest(dry=dry), contextlib.redirect_stdout(io.StringIO()) as output:
                    line="At most 6 row runs for this bisection; estimated 6.00 minutes.\n"
                    def execute(*args):
                        self.assertEqual(line,output.getvalue())
                    runner=Mock(side_effect=execute)
                    train_bisect.run_with_estimate(path,["fast","slow"],dry,runner)
                    self.assertEqual(line,output.getvalue())
                    self.assertEqual(0 if dry else 1,runner.call_count)
