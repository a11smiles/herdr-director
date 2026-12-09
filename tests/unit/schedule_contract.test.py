import json
from pathlib import Path
import runpy
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]
PARSE = runpy.run_path(str(ROOT / "director/bin/director-automation"))["cron_parse"]


class ScheduleContractTests(unittest.TestCase):
    def test_saved_ui_schedules_and_the_worker_agree_on_every_allowed_minute(self):
        expressions = ["2,7-11/2 * * * *", "*/15 * * * *", "5/20 * * * *",
                       "1,,2 * * * *", "1-2-3 * * * *", "*/2/3 * * * *", "1e1 * * * *"]
        expected = [[2, 7, 9, 11], [0, 15, 30, 45], [5, 25, 45], None, None, None, None]
        module = (ROOT / "mods/director/lib/cron.js").as_uri()
        js = """
            const {parseCron} = await import(process.argv[1]);
            const result = JSON.parse(process.argv[2]).map(expr => {
              try { return [...parseCron(expr).mi].sort((a, b) => a-b); }
              catch { return null; }
            });
            console.log(JSON.stringify(result));
        """
        preview = subprocess.check_output(["node", "--input-type=module", "-e", js, module,
                                           json.dumps(expressions)], text=True)
        worker = []
        for expression in expressions:
            try:
                worker.append(sorted(PARSE(expression)[0]))
            except ValueError:
                worker.append(None)
        for name, actual in (("Herdr preview", json.loads(preview)), ("scheduler", worker)):
            with self.subTest(component=name):
                self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
