import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime import train_bisect


class MatrixBisectCostTests(unittest.TestCase):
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
