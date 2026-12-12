from pathlib import Path
import runpy
import unittest

KIT = Path(__file__).resolve().parents[2] / "kit"
SERVER = {"image": "img", "memory": "8g", "sqlMemoryLimitMb": 4096, "readySeconds": 60, "poolLabel": "p", "kindLabel": "k"}


class SqlLeaseProbeTests(unittest.TestCase):
    def setUp(self):
        self.lease = runpy.run_path(str(KIT / "scripts/sql-lease.py"))

    def test_the_readiness_probe_uses_the_configured_client_else_finds_one_in_the_container(self):
        probe = self.lease["ready_probe"]
        self.assertIn("/srv/bin/sqlcmd -S localhost", probe(dict(SERVER, sqlcmd="/srv/bin/sqlcmd")))
        found = probe(SERVER)
        self.assertIn("command -v sqlcmd", found)
        self.assertIn("/opt/mssql-tools*/bin/sqlcmd", found)
        self.assertIn('SQLCMDPASSWORD="$MSSQL_SA_PASSWORD"', found)
        self.assertEqual(probe(), self.lease["READY_PROBE"])

    def test_the_sqlcmd_setting_is_optional_and_must_be_a_plain_path_or_name(self):
        pools = {"containerPattern": "db-<pool>-<kind>", "kinds": ["a"]}
        check = self.lease["check_server"]
        self.assertIsNone(check(dict(pools, server=SERVER)))
        self.assertIsNone(check(dict(pools, server=dict(SERVER, sqlcmd="/opt/mssql-tools/bin/sqlcmd"))))
        for bad in ("a b", "x; rm -rf /", "-S", 5, ""):
            with self.subTest(sqlcmd=bad):
                self.assertIn("sqlcmd", check(dict(pools, server=dict(SERVER, sqlcmd=bad))))
        self.assertIn("server must be an object", check(dict(pools, server=dict(SERVER, extra=1))))
