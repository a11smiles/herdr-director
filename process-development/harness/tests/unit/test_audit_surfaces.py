import csv
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2]/"audit/surfaces.py"


class SurfaceTests(unittest.TestCase):
    def test_partial_installation_and_read_only_legacy_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root/"home"
            main = root/"main"
            out = root/"reports"
            for directory in (home, main, out):
                directory.mkdir()
            (out/"2719-tree.json").write_text(json.dumps({"subIssues":{"totalCount":0,"nodes":[]}}))
            (out/"mvp1-board.json").write_text(json.dumps([{"data":{"organization":{"projectV2":{"items":{
                "nodes":[],"totalCount":0,"pageInfo":{"hasNextPage":False}}}}}}]))
            hook = main/".claude/settings.json"
            hook.parent.mkdir()
            hook.write_text(json.dumps({"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"check"}]}]}}))
            command = [sys.executable,"-IB",SCRIPT,"--home",home,"--main-checkout",main,"--output",out]
            subprocess.run(command,capture_output=True,check=True)
            with (out/"hook-routing.tsv").open() as file:
                rows = list(csv.DictReader(file,delimiter="\t"))
            self.assertEqual([(r["configuration"],r["target"]) for r in rows],[("main","check")])
            database = home/".pane/sessions.db"
            self.assertFalse(database.exists())
            database.parent.mkdir()
            con = sqlite3.connect(database)
            con.executescript("CREATE TABLE loops(id,name,cron,enabled,agent);"
                              "CREATE TABLE loop_runs(loop_id,slot_at_ms,status);"
                              "INSERT INTO loops VALUES(1,'hourly','0 * * * *',0,'codex');"
                              "INSERT INTO loop_runs VALUES(1,1000,'complete');")
            con.close()
            before = database.read_bytes()
            subprocess.run(command,capture_output=True,check=True)
            with (out/"legacy-timers.tsv").open() as file:
                row, = csv.DictReader(file,delimiter="\t")
            self.assertEqual((row["name"],row["enabled"],row["last outcome"]),("hourly","0","complete"))
            self.assertEqual(database.read_bytes(),before)
