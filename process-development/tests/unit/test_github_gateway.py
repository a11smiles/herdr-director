"""Every GitHub request of the process goes through one gateway that paces it, waits out a limit and sends it again."""
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from kit.runtime import github_gateway as gateway, remote_retry


KIT = Path(gateway.__file__).resolve().parents[1]
SHIMS = KIT/"scripts"/"github-gateway"
REFUSED = "fatal: unable to access 'https://github.com/o/r/': Failed to connect to github.com port 443 after 40 ms: Couldn't connect to server"


def done(code, stderr=b"", stdout=b""):
    return types.SimpleNamespace(returncode=code, stderr=stderr, stdout=stdout)


class Clock:
    def __init__(self):
        self.now, self.slept = 1_000_000.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 2))
        self.now += seconds


class ClassifyTests(unittest.TestCase):
    def test_a_gh_call_is_charged_to_its_budget_as_a_read_or_a_write(self):
        cases = {("api", "repos/o/r/pulls/1"): ("core", "read"),
                 ("api", "-X", "PATCH", "repos/o/r/issues/1", "-f", "body=x"): ("core", "write"),
                 ("api", "repos/o/r/issues/1/comments", "-f", "body=x"): ("core", "write"),
                 ("api", "-X", "GET", "search/issues", "-f", "q=x"): ("search", "read"),
                 ("api", "graphql", "-f", "query=query{viewer{login}}"): ("graphql", "read"),
                 ("api", "graphql", "-f", "query=mutation{resolveReviewThread(input:{}){clientMutationId}}"): ("graphql", "write"),
                 ("pr", "view", "1"): ("graphql", "read"), ("pr", "merge", "1"): ("graphql", "write"),
                 ("issue", "comment", "1", "--body-file", "-"): ("graphql", "write")}
        for argv, expected in cases.items():
            self.assertEqual(gateway.gh_request(list(argv)), expected, argv)

    def test_a_gh_call_that_asks_github_nothing_or_costs_nothing_is_not_held(self):
        for argv in (["auth", "token"], ["--version"], ["api", "rate_limit"], ["api", "/rate_limit", "--jq", "."], []):
            self.assertIsNone(gateway.gh_request(argv), argv)

    def test_only_a_git_command_that_connects_to_github_is_held(self):
        asked = []
        def url(command, **options):
            asked.append(command)
            return types.SimpleNamespace(stdout="https://github.com/o/r\n" if "origin" in command else "/srv/local.git\n")
        hold = lambda *argv: gateway.git_request(list(argv), "/usr/bin/git", run=url)
        self.assertEqual(hold("-C", "/repo", "-c", "a=b", "fetch", "--no-tags", "origin", "refs/pull/1/head"), ("git", "git"))
        self.assertEqual(asked[-1], ["/usr/bin/git", "-C", "/repo", "-c", "a=b", "ls-remote", "--get-url", "origin"])
        self.assertEqual(hold("ls-remote", "--exit-code", "https://github.com/o/r", "refs/heads/x"), ("git", "git"))
        self.assertEqual(hold("push", "ssh://git@ssh.github.com:443/o/r.git", "a:b"), ("git", "git"))
        for local in (("status",), ("-C", "/repo", "rev-parse", "HEAD"), ("fetch", "file:///x/y.git", "main"),
                      ("fetch", "mirror"), ("clone", "/srv/a.git", "b"), ("-c", "fetch.x=1", "show", "fetch")):
            self.assertIsNone(hold(*local), local)


class QueueTests(unittest.TestCase):
    def shared(self, tmp):
        clock = Clock()
        return gateway.Shared(tmp, clock=clock, sleep=clock.sleep), clock

    def test_requests_of_one_kind_from_any_process_start_their_spacing_apart(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, clock = self.shared(tmp)
            second = gateway.Shared(tmp, clock=clock, sleep=clock.sleep)
            first.turn("git", "git")
            second.turn("git", "git")
            first.turn("core", "read")
            second.turn("core", "write")
            second.turn("core", "write")
            self.assertEqual(clock.slept, [1.0, 1.0])

    def test_a_hold_on_a_resource_keeps_every_request_for_it_until_it_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared, clock = self.shared(tmp)
            shared.block("graphql", clock()+90)
            shared.block("graphql", clock()+30)
            shared.turn("core", "read")
            shared.turn("graphql", "read")
            self.assertEqual(clock.slept, [90.0])
            self.assertIn("graphql request waits 90 s", (Path(tmp)/"gateway.log").read_text())

    def test_a_budget_under_its_floor_is_held_until_the_reset_github_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared, clock = self.shared(tmp)
            calls = []
            def rate_limit(command, **options):
                calls.append(command)
                body = '{"resources":{"core":{"remaining":12,"reset":%d},"graphql":{"remaining":4000,"reset":%d}}}' % (clock()+600, clock()+600)
                return done(0, stdout=body.encode())
            shared.hold_under_floor("graphql", "/bin/gh", run=rate_limit)
            shared.hold_under_floor("core", "/bin/gh", run=rate_limit)
            shared.turn("graphql", "read")
            shared.turn("core", "read")
            self.assertEqual((clock.slept, calls), ([602.0], [["/bin/gh", "api", "rate_limit"]]))


class SendTests(unittest.TestCase):
    def send(self, replies, request=("core", "read"), budget=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        clock, sent = Clock(), []
        shared = gateway.Shared(self.tmp.name, clock=clock, sleep=clock.sleep)
        def run(command, **options):
            if command[1:] == ["api", "rate_limit"]:
                row = budget(clock) if budget else {}
                return done(0, stdout=__import__("json").dumps(dict(resources=row)).encode())
            sent.append(command)
            return replies.pop(0)
        answer = gateway.send(["/bin/gh", "api", "x"], request, shared, "/bin/gh", run=run, sleep=clock.sleep, clock=clock)
        return answer, sent, clock

    def test_a_rate_limit_answer_is_waited_out_and_the_request_sent_again(self):
        answer, sent, clock = self.send([done(1, b"HTTP 403: You have exceeded a secondary rate limit. Retry-After: 37"),
                                         done(1, b"gh: You have exceeded a secondary rate limit (HTTP 403)"), done(0, stdout=b"ok")])
        self.assertEqual((answer.stdout, len(sent), clock.slept), (b"ok", 3, [38.0, 60.0]))
        primary = lambda clock: {"core": dict(remaining=4000, reset=int(clock()+5000))}
        exhausted = lambda clock: {"core": dict(remaining=4000, reset=int(clock()+900))}
        answer, sent, clock = self.send([done(1, b"gh: API rate limit exceeded for user ID 1 (HTTP 403)"), done(0, stdout=b"ok")], budget=exhausted)
        self.assertEqual((answer.returncode, len(sent), clock.slept), (0, 2, [902.0]))

    def test_the_machine_wide_wrappers_refusal_is_waited_out_instead_of_returned(self):
        clock = Clock()
        at = __import__("time").strftime("%H:%M:%S", __import__("time").localtime(clock()+120))
        line = ("gh-gate: GitHub graphql budget 40 under floor 200 until %s EST; retry then.\n" % at).encode()
        answer, sent, clock = self.send([done(75, line), done(0, stdout=b"ok")], request=("graphql", "read"))
        self.assertEqual((answer.stdout, len(sent)), (b"ok", 2))
        self.assertTrue(120 <= clock.slept[0] <= 122, clock.slept)

    def test_a_refused_connection_is_sent_again_and_githubs_own_answer_is_returned_at_once(self):
        answer, sent, clock = self.send([done(128, REFUSED.encode()), done(128, REFUSED.encode()), done(0)], request=("git", "git"))
        self.assertEqual((answer.returncode, len(sent), clock.slept), (0, 3, [1, 2]))
        answer, sent, clock = self.send([done(1, b"gh: Not Found (HTTP 404)")])
        self.assertEqual((answer.returncode, len(sent), clock.slept), (1, 1, []))
        answer, sent, clock = self.send([done(128, REFUSED.encode())]*6, request=("git", "git"))
        self.assertEqual((answer.returncode, len(sent)), (128, 6))


class PathTests(unittest.TestCase):
    def test_install_puts_the_gateway_first_once_and_the_real_tool_runs_without_it(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": "/usr/bin:/bin"}
            self.assertTrue(gateway.install(env))
            self.assertTrue(gateway.install(env))
            self.assertEqual(env["PATH"], os.pathsep.join([str(SHIMS), "/usr/bin", "/bin"]))
            self.assertEqual(env[gateway.STATE], str(Path(home)/".process/state/github-gateway"))
            inner = gateway.outside(env)
            self.assertEqual((inner["PATH"], inner[gateway.INSIDE]), ("/usr/bin:/bin", "1"))
            self.assertFalse(gateway.install({"HOME": home}, kit=home))

    def test_the_git_shim_hands_local_commands_to_the_real_git_and_remote_ones_to_the_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)/"bin"
            tools.mkdir()
            (tools/"git").write_text('#!/bin/sh\necho "real $*"\n')
            (tools/"git").chmod(0o755)
            env = {"PATH": os.pathsep.join([str(SHIMS), str(tools), "/usr/bin", "/bin"]), "HOME": tmp,
                   gateway.STATE: str(Path(tmp)/"state")}
            run = lambda *argv, **more: subprocess.run([str(SHIMS/"git"), *argv], capture_output=True, text=True, env={**env, **more}, timeout=60)
            self.assertEqual(run("-C", "/x", "status").stdout, "real -C /x status\n")
            self.assertEqual(run("-c", "a=fetch", "log", "fetch").stdout, "real -c a=fetch log fetch\n")
            self.assertEqual(run("fetch", "/srv/local.git").stdout, "real fetch /srv/local.git\n")
            self.assertFalse((Path(tmp)/"state").exists())
            self.assertEqual(run("ls-remote", "https://github.com/o/r", "HEAD").stdout, "real ls-remote https://github.com/o/r HEAD\n")
            self.assertIn('"git"', (Path(tmp)/"state"/"pace.json").read_text())
            started = __import__("time").monotonic()
            for _ in range(3):
                run("ls-remote", "https://github.com/o/r", "HEAD", **{gateway.UNPACED: "1"})
            self.assertLess(__import__("time").monotonic()-started, 2.5)

    def test_the_gh_shim_sends_a_request_through_and_passes_its_output_and_exit_code_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)/"bin"
            tools.mkdir()
            (tools/"gh").write_text('#!/bin/sh\n[ "$1" = api ] && [ "$2" = rate_limit ] && { echo "{}"; exit 0; }\n'
                                    'echo "out $* $PROCESS_GITHUB_GATEWAY_INSIDE"; echo "gh: Not Found (HTTP 404)" >&2; exit 4\n')
            (tools/"gh").chmod(0o755)
            env = {"PATH": os.pathsep.join([str(SHIMS), str(tools), "/usr/bin", "/bin"]), "HOME": tmp,
                   gateway.STATE: str(Path(tmp)/"state")}
            answer = subprocess.run([str(SHIMS/"gh"), "pr", "view", "7"], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual((answer.returncode, answer.stdout, answer.stderr), (4, "out pr view 7 1\n", "gh: Not Found (HTTP 404)\n"))


class NoBypassTests(unittest.TestCase):
    """The gateway works through PATH. A call can only pass it by naming a binary outright or by running with a PATH
    it built itself, so both are closed lists."""
    SOURCES = [path for path in KIT.rglob("*") if path.is_file() and path.suffix in {".py", ".sh", ".cjs", ".js", ".mjs", ""}
               and "tests" not in path.parts and "templates" not in path.parts and "__pycache__" not in path.parts
               and SHIMS not in path.parents]
    # Files that run a child on a PATH of their own. Each runs local tools only: none of them reaches GitHub.
    OWN_PATH = {"runtime/promotion_matrix.py", "runtime/coaching_changes.py", "scripts/plan_review.py",
                "scripts/sql_pair.py", "scripts/test_environment.py", "runtime/governor_check.py", "scripts/run_checks.py"}

    def text(self, path):
        try:
            return path.read_text()
        except (UnicodeDecodeError, OSError):
            return ""

    def test_no_source_names_a_gh_or_git_binary_by_its_absolute_path(self):
        named = re.compile(r"""["'](?:/usr(?:/local)?/bin|/opt/homebrew/bin|/bin)/(?:gh|git)["']""")
        found = sorted(str(path.relative_to(KIT)) for path in self.SOURCES if named.search(self.text(path)))
        self.assertEqual(found, [])

    def test_only_the_known_local_tools_build_a_path_of_their_own(self):
        built = re.compile(r"""["']PATH["']\s*:\s*|\bPATH\s*=\s*(?!os\.environ\[)""")
        found = {str(path.relative_to(KIT)) for path in self.SOURCES
                 if path.suffix == ".py" and built.search(self.text(path))}
        self.assertEqual(found-self.OWN_PATH-{"runtime/github_gateway.py", "scripts/heavy_lane.py", "scripts/qa-gate-check.py"}, set())

    def test_every_python_entry_point_installs_the_gateway_and_the_shims_are_executable(self):
        for name in ("process", "process-broker", "process-job"):
            self.assertIn("github_gateway.install()", (KIT/"bin"/name).read_text(), name)
        for name in ("gh", "git", "github-git"):
            self.assertTrue((SHIMS/name).stat().st_mode & stat.S_IXUSR, name)
        with patch.dict(os.environ, {remote_retry.GATEWAY: "/x"}):
            replies = [done(128, REFUSED)]
            self.assertEqual(remote_retry.run(["git"], sleep=self.fail, runner=lambda *a, **k: replies.pop(0)).returncode, 128)
