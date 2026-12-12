"""Tests of the kit's SQL cleanup adapter (scripts/sql_cleanup.py), configured by a project's cleanup.sql.

A fake `docker` on PATH answers per container from a scenario file and records each SQL payload, so nothing reaches
docker or a SQL server. The retained runner stages the shipped kit beside this file's tests folder.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), "kit", "scripts", "sql_cleanup.py")

DOCKER = """#!%s
import json, os, sys, time
args = sys.argv[1:]
if args[:2] != ["exec", "-i"]:
    sys.exit(97)
container = args[2]
payload = sys.stdin.read()
state = os.environ["FAKE_STATE"]
with open(os.path.join(state, "docker.log"), "a") as f:
    f.write(json.dumps({"container": container, "command": args[-1], "payload": payload}) + "\\n")
dropped = os.path.join(state, "dropped-" + container)
if "DROP DATABASE" in payload:
    open(dropped, "w").close()
with open(os.path.join(state, "scenario.json")) as f:
    rules = json.load(f).get(container, [])
for rule in rules:
    if rule["match"] in payload and not (rule.get("unless_dropped") and os.path.exists(dropped)):
        time.sleep(rule.get("sleep", 0))
        sys.stdout.write(rule.get("stdout", ""))
        sys.stderr.write(rule.get("stderr", ""))
        sys.exit(rule.get("exit", 0))
sys.exit(0)
""" % sys.executable
STUB_FIXTURE = '''import os
import subprocess


def approved_server(kind):
    return {"container": "ex-" + os.environ["TEST_POOL"] + "-" + kind}


class SqlFixture:
    def __init__(self, server, output, manifest):
        self.server = server

    def admin(self, sql):
        done = subprocess.run(["docker", "exec", "-i", self.server["container"], "bash", "-c", "ADMIN"], input=sql + "\\nGO\\n",
                              text=True, capture_output=True, timeout=90)
        if done.returncode:
            raise RuntimeError("SQL command failed")


def drop_login_sql(principal):
    return "DROP LOGIN [%s];" % principal
'''
TEST_SQL = {"fixture": "tools/fixture_stub.py", "servers": ["worker", "repository"], "databasePattern": "ExDb_[0-9a-f]{4}",
            "loginPattern": "ex_login_[0-9a-f]{4}", "markerProperty": "ExOwnerMarker", "owners": ["owner-one", "owner-two"],
            "queryCommand": "sqlcmd-example -h -1", "timeoutSeconds": 60}
PRESENT = {"match": "'present'", "stdout": "present\n"}
ABSENT = {"match": "'present'", "stdout": "absent\n"}
OWNED = {"match": "'owned'", "stdout": "owned\n"}
DATABASE = "ExDb_00aa"


class AdapterCase(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.repo = os.path.join(self.dir, "repo")
        for folder in ("tools", ".process"):
            os.makedirs(os.path.join(self.repo, folder))
        self.bin, self.state = os.path.join(self.dir, "bin"), os.path.join(self.dir, "state")
        os.makedirs(self.bin)
        os.makedirs(self.state)
        with open(os.path.join(self.repo, "tools", "fixture_stub.py"), "w") as f:
            f.write(STUB_FIXTURE)
        with open(os.path.join(self.bin, "docker"), "w") as f:
            f.write(DOCKER)
        os.chmod(os.path.join(self.bin, "docker"), 0o755)
        self.write_sql(TEST_SQL)

    def write_sql(self, sql):
        with open(os.path.join(self.repo, ".process", "project.json"), "w") as f:
            json.dump({"cleanup": {"sql": sql}}, f)

    def scenario(self, worker=(), repository=()):
        with open(os.path.join(self.state, "scenario.json"), "w") as f:
            json.dump({"ex-p-worker": list(worker), "ex-p-repository": list(repository)}, f)

    def adapter(self, *args, repo=None, **env):
        done = subprocess.run([sys.executable, "-I", "-B", ADAPTER, *args],
                              env=dict({"PROCESS_PROJECT_ROOT": repo or self.repo, "PATH": self.bin + ":/usr/bin:/bin", "FAKE_STATE": self.state, "TEST_POOL": "p",
                                        "TMPDIR": self.dir, "HOME": self.dir}, **env),
                              capture_output=True, text=True, timeout=60, cwd=repo or self.repo)
        return done.returncode, done.stdout, done.stderr

    def sent(self):
        path = os.path.join(self.state, "docker.log")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f.read().splitlines()]

    def payloads(self):
        return [call["payload"] for call in self.sent()]


class Check(AdapterCase):
    def test_c2_a_refused_name_makes_no_docker_call(self):
        self.scenario([PRESENT])
        self.assertEqual(0, self.adapter("check", "database", DATABASE)[0])
        self.assertEqual(1, len(self.sent()))
        for kind, name in (("database", "ExDb_00aa; DROP DATABASE x"), ("database", "master"), ("login", DATABASE),
                           ("database", "ex_login_00aa"), ("login", "ex_login_00aa'")):
            code, out, err = self.adapter("check", kind, name)
            self.assertEqual(2, code, (kind, name))
        self.assertEqual(1, len(self.sent()))

    def test_c2_present_exits_0_and_absent_on_both_servers_exits_1_with_absent(self):
        self.scenario([PRESENT], [ABSENT])
        self.assertEqual(0, self.adapter("check", "database", DATABASE)[0])
        self.scenario([ABSENT], [ABSENT])
        code, out, err = self.adapter("check", "database", DATABASE)
        self.assertEqual((1, "absent\n"), (code, err))
        self.scenario([{"match": "sys.server_principals", "stdout": "present\n"}], [])
        self.assertEqual(0, self.adapter("check", "login", "ex_login_00aa")[0])

    def test_c2_any_other_answer_is_a_failure_never_presence_or_absence(self):
        self.scenario([ABSENT], [ABSENT])
        self.assertEqual(1, self.adapter("check", "database", DATABASE)[0])
        answers = ({"exit": 1}, {"stdout": "Msg 208, Level 16: Invalid object name\n"}, {"stdout": ""},
                   {"stdout": "present\nabsent\n"}, {"stdout": "1\n"}, {"stdout": "present\n", "sleep": 30})
        for answer in answers:
            self.write_sql(dict(TEST_SQL, timeoutSeconds=2 if "sleep" in answer else 60))
            self.scenario([dict(PRESENT, **answer)])
            code, out, err = self.adapter("check", "database", DATABASE)
            self.assertEqual(3, code, answer)
            self.assertNotEqual("absent\n", err)
        self.scenario([ABSENT], [dict(ABSENT, exit=1)])
        self.assertEqual(3, self.adapter("check", "database", DATABASE)[0])


class Remove(AdapterCase):
    def test_c2_remove_database_sends_the_ownership_query_then_the_guarded_drop_and_no_login_drop(self):
        self.scenario([dict(OWNED), PRESENT], [ABSENT])
        code, out, err = self.adapter("remove", "database", DATABASE)
        self.assertEqual(0, code, err)
        payloads = self.payloads()
        drops = [index for index, payload in enumerate(payloads) if "DROP DATABASE" in payload]
        owned = [index for index, payload in enumerate(payloads) if "'owned'" in payload]
        self.assertEqual(1, len(drops))
        self.assertEqual(1, len(owned))
        self.assertLess(owned[0], drops[0])
        for payload in payloads:
            self.assertNotIn("DROP LOGIN", payload)
        self.assertIn("ExOwnerMarker", payloads[drops[0]])
        self.assertIn("THROW", payloads[drops[0]])
        self.assertIn("SINGLE_USER WITH ROLLBACK IMMEDIATE", payloads[drops[0]])

    def test_c2_alternate_marker_property_and_owners_are_what_the_query_and_the_guard_use(self):
        self.write_sql(dict(TEST_SQL, markerProperty="OtherMarker", owners=["alpha"]))
        self.scenario([OWNED, PRESENT], [ABSENT])
        self.assertEqual(0, self.adapter("remove", "database", DATABASE)[0])
        for payload in (p for p in self.payloads() if "'owned'" in p or "DROP DATABASE" in p):
            self.assertIn("OtherMarker", payload)
            self.assertIn("alpha", payload)
            self.assertNotIn("ExOwnerMarker", payload)
            self.assertNotIn("owner-one", payload)

    def test_c2_unowned_and_malformed_ownership_answers_exit_3_and_send_no_drop(self):
        self.scenario([OWNED, PRESENT], [ABSENT])
        self.assertEqual(0, self.adapter("remove", "database", DATABASE)[0])
        self.assertEqual(1, sum("DROP" in payload for payload in self.payloads()))
        for answer in ({"stdout": "unowned\n"}, {"stdout": "maybe\n"}, {"stdout": ""}, {"exit": 1}):
            os.remove(os.path.join(self.state, "docker.log"))
            self.scenario([dict(OWNED, **answer), PRESENT], [ABSENT])
            code, out, err = self.adapter("remove", "database", DATABASE)
            self.assertEqual(3, code, answer)
            self.assertEqual([], [payload for payload in self.payloads() if "DROP" in payload], answer)

    def test_c2_remove_login_sends_only_the_login_drop(self):
        self.scenario([{"match": "sys.server_principals", "stdout": "present\n"}], [])
        code, out, err = self.adapter("remove", "login", "ex_login_00aa")
        self.assertEqual(0, code, err)
        drops = [payload for payload in self.payloads() if "DROP" in payload]
        self.assertEqual(1, len(drops))
        self.assertIn("DROP LOGIN [ex_login_00aa]", drops[0])
        self.assertNotIn("DROP DATABASE", drops[0])

    def test_c2_other_databases_and_logins_on_the_server_receive_no_statement_naming_them(self):
        self.scenario([OWNED, PRESENT], [ABSENT])
        self.assertEqual(0, self.adapter("remove", "database", DATABASE)[0])
        self.assertEqual([], [payload for payload in self.payloads() if "ExDb_00bb" in payload or "ex_login_00bb" in payload])
        self.assertTrue(all(DATABASE in payload for payload in self.payloads()))

    def test_c7_the_fixture_path_patterns_and_owners_come_from_the_project(self):
        self.write_sql(dict(TEST_SQL, databasePattern="Alt_[0-9]{2}"))
        self.scenario([PRESENT])
        self.assertEqual(0, self.adapter("check", "database", "Alt_12")[0])
        self.assertEqual(2, self.adapter("check", "database", DATABASE)[0])



if __name__ == "__main__":
    unittest.main()
