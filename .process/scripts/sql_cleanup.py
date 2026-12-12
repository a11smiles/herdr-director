"""This project's SQL adapter for run-cleanup: check or remove one synthetic database or login.

Usage: sql_cleanup.py remove|check database|login <name>

Inputs. The project's project.json, `cleanup.sql`: fixture (the fixture tool, a path from the repository root), servers (the fixture
server kinds to search, in order), databasePattern and loginPattern (a name must fully match one before any docker
call), markerProperty and owners (the database-level extended property and its values that mark a synthetic database),
queryCommand (the in-container command that answers one query from stdin) and timeoutSeconds (optional, default 90).
The fixture tool is imported by path; its `approved_server(kind)` names the container of each server kind of the pool
the environment selects, its `SqlFixture.admin` runs the removal SQL and its `drop_login_sql` is the login drop. This
file holds only the statement shapes: no name, path, pattern or owner.

check. For each configured server one query whose only output is a token, run with the same docker-exec form as the
fixture tool (`docker exec -i <container> bash -c <queryCommand>`, the SQL on stdin), stdout captured. The answer is
valid only when the call exits 0 and stdout, stripped, is exactly `present` or `absent`. Present on a server: exit 0.
`absent` on every server: `absent` on stderr, exit 1. Any other exit, output, error or timeout is a failure (exit 3),
never presence or absence.

remove database. On the server where it is present: (1) an ownership query, validated like check, whose answer must be
exactly `owned` or `unowned` (`owned` when the database's property markerProperty holds one of owners); (2) only after
`owned`, a second batch that sets the database to single-user and drops it, still guarded by the same marker condition
(THROW when absent). `unowned`, or a failed or malformed ownership answer: exit 3 and no second batch. It drops the
database only, never a login. Absent everywhere: exit 0, nothing sent.

remove login. On the server where it is present, the fixture tool's `drop_login_sql(<name>)`, nothing else.

Exit codes: 0 done (or present); 1 absent (check only); 2 bad arguments, a refused name or a wrong configuration; 3 a
call failed or answered in the wrong shape, or the database is not owned.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)  # python3 -I leaves this folder off sys.path
from train_project import project_file  # noqa: E402

PROJECT_FILE = project_file(HERE)  # the project's project.json, selected as the other shared scripts select it
ROOT = os.path.dirname(os.path.dirname(PROJECT_FILE))  # the project checkout; the fixture path is relative to it
USAGE = "usage: sql_cleanup.py remove|check database|login <name>"
SAFE_NAME = re.compile(r"[A-Za-z0-9_]{1,128}")
SAFE_VALUE = re.compile(r"[A-Za-z0-9_.-]+")
TIMEOUT_DEFAULT = 90


class Fail(Exception):
    """The run ends with `code` and one line `message` on stderr."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def read_config():
    """The `cleanup.sql` object of project.json, checked."""
    try:
        with open(PROJECT_FILE, encoding="utf-8") as f:
            sql = json.load(f)["cleanup"]["sql"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Fail(2, "sql_cleanup: cleanup.sql can't be read from %s: %s" % (PROJECT_FILE, error))
    if not isinstance(sql, dict):
        raise Fail(2, "sql_cleanup: cleanup.sql must be an object")
    for key in ("fixture", "databasePattern", "loginPattern", "markerProperty", "queryCommand"):
        if not isinstance(sql.get(key), str) or not sql[key]:
            raise Fail(2, "sql_cleanup: cleanup.sql.%s must be a non-empty string" % key)
    for key in ("servers", "owners"):
        if not isinstance(sql.get(key), list) or not sql[key] or not all(isinstance(v, str) and v for v in sql[key]):
            raise Fail(2, "sql_cleanup: cleanup.sql.%s must be a non-empty list of strings" % key)
    if not SAFE_VALUE.fullmatch(sql["markerProperty"]) or not all(SAFE_VALUE.fullmatch(v) for v in sql["owners"]):
        raise Fail(2, "sql_cleanup: cleanup.sql.markerProperty and owners may hold only letters, digits, . _ and -")
    timeout = sql.get("timeoutSeconds", TIMEOUT_DEFAULT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise Fail(2, "sql_cleanup: cleanup.sql.timeoutSeconds must be a positive number")
    return sql


def load_fixture(config):
    """The fixture tool, imported by path."""
    path = os.path.join(ROOT, config["fixture"])
    spec = importlib.util.spec_from_file_location("sql_cleanup_fixture", path) if os.path.isfile(path) else None
    if spec is None:
        raise Fail(2, "sql_cleanup: cleanup.sql.fixture %s is not a file" % config["fixture"])
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as error:
        raise Fail(3, "sql_cleanup: the fixture tool can't be loaded: %s" % type(error).__name__)
    return module


def presence_sql(noun, name):
    """The query whose only output is `present` or `absent`."""
    found = ("DB_ID(N'%s') IS NOT NULL" % name if noun == "database" else
             "EXISTS(SELECT 1 FROM sys.server_principals WHERE name=N'%s')" % name)
    return "SET NOCOUNT ON; SELECT CASE WHEN %s THEN 'present' ELSE 'absent' END;" % found


def marker_condition(name, config, quote):
    """The marker test over the database's own extended properties, with quotes `quote` around the literals."""
    return ("FROM [%s].sys.extended_properties WHERE class=0 AND name=%s%s%s AND CONVERT(nvarchar(80),value) IN (%s)" % (
        name, quote, config["markerProperty"], quote, ",".join(quote + owner + quote for owner in config["owners"])))


def ownership_sql(name, config):
    """The query whose only output is `owned` or `unowned`."""
    return "SET NOCOUNT ON; SELECT CASE WHEN EXISTS(SELECT 1 %s) THEN 'owned' ELSE 'unowned' END;" % marker_condition(
        name, config, "'")


def drop_sql(name, config):
    """The guarded drop batch of one database: the same marker condition, THROW when it no longer holds."""
    return ("IF DB_ID(N'%s') IS NOT NULL\nBEGIN\n"
            "DECLARE @owned int; EXEC sys.sp_executesql N'SELECT @owned=COUNT(*) %s', N'@owned int OUTPUT', @owned=@owned OUTPUT;\n"
            "IF @owned<>1 THROW 51000,'Synthetic owner marker absent',1;\n"
            "ALTER DATABASE [%s] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;\nDROP DATABASE [%s];\nEND" % (
                name, marker_condition(name, config, "''"), name, name))


def answer(server, sql, config, allowed):
    """The validated token one query printed: a failed call or any other output is Fail(3)."""
    try:
        done = subprocess.run(["docker", "exec", "-i", server["container"], "bash", "-c", config["queryCommand"]],
                              input=sql + "\nGO\n", text=True, capture_output=True,
                              timeout=config.get("timeoutSeconds", TIMEOUT_DEFAULT))
    except subprocess.TimeoutExpired:
        raise Fail(3, "sql_cleanup: the query timed out")
    except (OSError, ValueError) as error:
        raise Fail(3, "sql_cleanup: the query can't start: %s" % type(error).__name__)
    if done.returncode != 0:
        raise Fail(3, "sql_cleanup: the query exited %d" % done.returncode)
    token = done.stdout.strip()
    if token not in allowed:
        raise Fail(3, "sql_cleanup: the query answered with an unexpected shape")
    return token


def find(fixture, config, noun, name):
    """The server of the first configured kind where the name is present, or None when it is absent on every server."""
    for kind in config["servers"]:
        try:
            server = fixture.approved_server(kind)
        except Exception as error:
            raise Fail(3, "sql_cleanup: no server for %s: %s" % (kind, type(error).__name__))
        if answer(server, presence_sql(noun, name), config, ("present", "absent")) == "present":
            return server
    return None


def admin(fixture, server, sql):
    """Run `sql` through the fixture tool's SqlFixture.admin."""
    class Unsaved(fixture.SqlFixture):
        def save(self):
            """admin keeps no manifest, so a failed command writes nothing and this adapter needs no output folder."""

    try:
        Unsaved(server, None, {}).admin(sql)
    except Exception as error:
        raise Fail(3, "sql_cleanup: the removal failed: %s" % type(error).__name__)


def run(action, noun, name):
    """The exit code of one action."""
    config = read_config()
    pattern = config["databasePattern" if noun == "database" else "loginPattern"]
    try:
        matched = re.fullmatch(pattern, name) and SAFE_NAME.fullmatch(name)
    except re.error as error:
        raise Fail(2, "sql_cleanup: the %s pattern is not a regular expression: %s" % (noun, error))
    if not matched:
        raise Fail(2, "sql_cleanup: refused name")
    fixture = load_fixture(config)
    server = find(fixture, config, noun, name)
    if action == "check":
        if server is None:
            print("absent", file=sys.stderr)
            return 1
        return 0
    if server is None:
        return 0
    if noun == "login":
        admin(fixture, server, fixture.drop_login_sql(name))
        return 0
    if answer(server, ownership_sql(name, config), config, ("owned", "unowned")) != "owned":
        raise Fail(3, "sql_cleanup: the database does not hold an owner marker")
    admin(fixture, server, drop_sql(name, config))
    return 0


def main(argv):
    """The exit code of one run."""
    if len(argv) != 3 or argv[0] not in ("remove", "check") or argv[1] not in ("database", "login"):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        return run(*argv)
    except Fail as fail:
        print(fail.message, file=sys.stderr)
        return fail.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
