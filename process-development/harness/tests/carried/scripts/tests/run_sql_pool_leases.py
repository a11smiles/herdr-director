"""Tests for #1847: SQL pools are leased per task, and no long-lived session owns one. project.json lists no session
pools, the pool notes say the session pools are retired and only the Codex pool is reserved, and sql-lease still reads
the project's configuration.

Usage: python3 -I -B run_sql_pool_leases.py
"""
import json
import os
import re
import subprocess
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
PROCESS = os.path.join(here, "..", "..")
PROJECT = os.path.join(PROCESS, "project.json")
NOTES = os.path.join(PROCESS, "project", "sql-pools.md")
INDEX = os.path.join(PROCESS, "project", "README.md")
RETIRED = ("a", "a2", "b", "c4")  # the session pools #1847 retires


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class SessionPoolsAreRetired(unittest.TestCase):
    def setUp(self):
        self.pools = json.loads(read(PROJECT))["sqlPools"]
        self.notes = read(NOTES)

    def test_project_json_lists_no_session_pools(self):
        self.assertNotIn("sessions", self.pools)

    def test_tasks_lease_the_five_pools_and_only_codex_is_reserved(self):
        self.assertEqual(self.pools["pools"], ["pool-%d" % n for n in range(1, 6)])
        self.assertEqual(list(self.pools["reserved"]), ["codex"])
        self.assertEqual(self.pools["reviewerPool"], "codex")

    def test_the_notes_no_longer_describe_session_owned_pools(self):
        # The retired key may be named (the Retired section does); what must go is the text that says it is in use.
        for stale in ("lists the explicit session pool names in use", "Each session can run its own",
                      "Add a name when a\n  session creates its pool"):
            self.assertNotIn(stale, self.notes)
        self.assertNotRegex(self.notes, r"(?i)session pool name")

    def test_the_notes_say_a_task_leases_a_pool_and_a_session_owns_none(self):
        self.assertRegex(self.notes, r"(?i)no long-lived session owns a pool")
        self.assertRegex(self.notes, r"(?i)leases? a pool")

    def test_the_notes_record_each_retired_session_pool(self):
        section = self.notes.split("## Retired session pools", 1)
        self.assertEqual(len(section), 2, "the notes need a `## Retired session pools` section")
        for name in RETIRED:
            self.assertRegex(section[1], r"`%s`" % re.escape(name))
        self.assertRegex(section[1], r"(?i)only .*codex")

    def test_the_project_index_describes_leasing_not_per_session_pools(self):
        row = [line for line in read(INDEX).splitlines() if "sql-pools.md" in line]
        self.assertEqual(len(row), 1)
        self.assertNotRegex(row[0], r"(?i)per-session")

    def test_sql_lease_still_reads_the_project_and_reports_free_pools(self):
        done = subprocess.run([sys.executable, "-I", "-B", os.path.join(PROCESS, "scripts", "sql-lease.py"), "free"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60,
                              env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
                                   "DIRECTOR_SETTINGS_DIR": os.path.join(os.environ.get("TMPDIR", "/tmp"), "no-director")})
        self.assertIn(done.returncode, (0, 3), done.stderr)  # 3 is only "every pool is held"
        self.assertNotIn("sessions", done.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
