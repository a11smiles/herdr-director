"""Coverage tests for the kit's scripts/move_map.py, the shared-kit move inventory; run with python3 -I -B.

Each synthetic test builds a git repository in a temporary directory, writes its own data file and runs the
generator as a command, so it reads only the pinned tree. """
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GENERATOR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), "kit", "scripts", "move_map.py")
DISPOSITION = "redundant delegate, removed"

DOUBLE_QUOTED_FORWARDER = (
    "import os\nimport runpy\n"
    "ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))\n"
    "MOVED = os.path.join(ROOT, \".process\", \"project\", \"tests\", os.path.basename(__file__))\n"
    "runpy.run_path(MOVED, run_name=\"__main__\")\n"
)
SINGLE_QUOTED_FORWARDER = (
    "import os\n"
    "HERE = os.path.realpath(__file__)\n"
    "ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))\n"
    "MOVED = os.path.join(ROOT, '.process', 'project', 'tests', os.path.basename(HERE))\n"
    "exec(compile(open(MOVED).read(), MOVED, 'exec'))\n"
)
IMPORTER = (
    "import importlib.util\nimport os\n"
    "from test_gamma import main\n"
    "HERE = os.path.dirname(os.path.realpath(__file__))\n"
    "SPEC = importlib.util.spec_from_file_location(\n"
    "    'gamma', os.path.join(HERE, '..', '..', 'project', 'tests', os.path.basename(__file__)))\n"
)

FORWARDER_HEAD = ("import os\nimport runpy\n"
                  "ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))\n")
OWN_JOIN = "os.path.join(ROOT, '.process', 'project', 'tests', os.path.basename(__file__))"
DELEGATE_FORMS = {
    "run_named.py": "NAME = os.path.basename(__file__)\n"
                    "MOVED = os.path.join(ROOT, '.process', 'project', 'tests', NAME)\n"
                    "runpy.run_path(MOVED, run_name='__main__')\n",
    "run_literal_own.py": "MOVED = os.path.join(ROOT, '.process', 'project', 'tests', 'run_literal_own.py')\n"
                          "runpy.run_path(MOVED, run_name='__main__')\n",
    "run_local.py": "def main():\n    name = os.path.basename(__file__)\n"
                    "    moved = os.path.join(ROOT, '.process', 'project', 'tests', name)\n"
                    "    runpy.run_path(moved, run_name='__main__')\n\n\nmain()\n",
    "run_reused_elsewhere.py": "MOVED = %s\n\n\ndef other():\n    MOVED = 'other.py'\n    return MOVED\n\n\n"
                               "runpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_path_name.py": "MOVED = %s\nrunpy.run_path(path_name=MOVED, run_name='__main__')\n" % OWN_JOIN,
    "run_open_mode.py": "MOVED = %s\nexec(open(MOVED, 'rb').read())\n" % OWN_JOIN,
    "run_compile_name.py": "MOVED = %s\nexec(compile(open(MOVED).read(), 'runner', 'exec'))\n" % OWN_JOIN,
    "run_compile_file_name.py": "MOVED = %s\nexec(compile(open(MOVED).read(), __file__, 'exec'))\n" % OWN_JOIN,
    "run_open_read_mode.py": "MOVED = %s\nexec(open(MOVED, 'r').read())\n" % OWN_JOIN,
    "run_global_declared.py": "MOVED = %s\n\n\ndef helper():\n    global MOVED\n    return MOVED\n\n\n"
                              "runpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_nonlocal_elsewhere.py": "MOVED = %s\n\n\ndef outer():\n    MOVED = 'other.py'\n\n    def inner():\n"
                                 "        nonlocal MOVED\n        MOVED = 'again.py'\n    return inner\n\n\n"
                                 "runpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_file_shadowed_elsewhere.py": "MOVED = %s\n\n\ndef helper(__file__):\n    return __file__\n\n\n"
                                      "runpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_main_guard.py": "if __name__ == '__main__':\n    runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_transitive.py": "def inner():\n    runpy.run_path(%s, run_name='__main__')\n\n\ndef main():\n    inner()\n\n\n"
                         "if __name__ == '__main__':\n    main()\n" % OWN_JOIN,
    "run_from_import.py": "from runpy import run_path\nrun_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_if_true.py": "if True:\n    runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_bound_before_call.py": "MOVED = %s\n\n\ndef main():\n    runpy.run_path(MOVED, run_name='__main__')\n\n\n"
                                "main()\n" % OWN_JOIN,
    "run_long_chain.py": "A0 = %s\n%srunpy.run_path(A99)\n" % (
        OWN_JOIN, "".join("A%d = A%d\n" % (index, index - 1) for index in range(1, 100))),
}
NON_DELEGATE_FORMS = {
    "run_literal_other.py": "runpy.run_path(os.path.join(ROOT, '.process', 'project', 'tests', 'run_other.py'))\n",
    "run_basename_other.py": "OTHER = os.path.join(ROOT, 'elsewhere', 'run_other.py')\n"
                             "runpy.run_path(os.path.join(ROOT, '.process', 'project', 'tests', "
                             "os.path.basename(OTHER)))\n",
    "run_named_other.py": "NAME = os.path.basename(os.path.join(ROOT, 'elsewhere', 'run_other.py'))\n"
                          "runpy.run_path(os.path.join(ROOT, '.process', 'project', 'tests', NAME))\n",
    "run_one_dirname.py": "NEAR = os.path.dirname(os.path.realpath(__file__))\n"
                          "runpy.run_path(os.path.join(NEAR, '.process', 'project', 'tests', "
                          "os.path.basename(__file__)))\n",
    "run_global_write.py": "MOVED = %s\n\n\ndef helper():\n    global MOVED\n    MOVED = 'other.py'\n\n\n"
                           "runpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_file_rebound.py": "__file__ = os.path.join(ROOT, 'elsewhere', 'x', 'y', 'z', 'run_file_rebound.py')\n"
                           "runpy.run_path(%s)\n" % OWN_JOIN,
    "run_trailing.py": "runpy.run_path(os.path.join(ROOT, '.process', 'project', 'tests', "
                       "os.path.basename(__file__), 'data.py'))\n",
    "run_inside.py": "MOVED = %s\nrunpy.run_path(MOVED + '.disabled')\n" % OWN_JOIN,
    "run_reassigned.py": "MOVED = %s\nMOVED = os.path.join(ROOT, 'other.py')\nrunpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_inner.py": "MOVED = os.path.join(ROOT, 'other.py')\n\n\ndef target():\n    MOVED = %s\n    return MOVED\n\n\n"
                    "runpy.run_path(MOVED)\n" % OWN_JOIN,
    "run_local_rebound.py": "def main():\n    moved = %s\n    moved = os.path.join(ROOT, 'other.py')\n"
                            "    runpy.run_path(moved)\n\n\nmain()\n" % OWN_JOIN,
    "run_never_called.py": "def helper():\n    runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_fake_runpy.py": "class Fake:\n    def run_path(self, *arguments, **options):\n        return {}\n\n\n"
                         "runpy = Fake()\nrunpy.run_path(%s)\n" % OWN_JOIN,
    "run_rebound_exec.py": "def exec(code):\n    return code\n\n\nexec(open(%s).read())\n" % OWN_JOIN,
    "run_rebound_open.py": "def open(path, mode='r'):\n    return None\n\n\nexec(open(%s).read())\n" % OWN_JOIN,
    "run_fake_os.py": "import types\nos = types.SimpleNamespace(path=None)\nrunpy.run_path(%s)\n" % OWN_JOIN,
    "run_cyclic.py": "A = B\nB = A\nrunpy.run_path(A)\n",
    "run_two_targets.py": "runpy.run_path(%s)\nrunpy.run_path(os.path.join(ROOT, 'other.py'))\n" % OWN_JOIN,
    "run_if_false.py": "if False:\n    runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_if_zero.py": "if 0:\n    runpy.run_path(%s)\n" % OWN_JOIN,
    "run_while_none.py": "while None:\n    runpy.run_path(%s)\n" % OWN_JOIN,
    "run_if_true_else.py": "if True:\n    pass\nelse:\n    runpy.run_path(%s)\n" % OWN_JOIN,
    "run_star_args.py": "ARGS = [%s]\nrunpy.run_path(%s, run_name='__main__')\nrunpy.run_path(*ARGS)\n"
                        % (OWN_JOIN, OWN_JOIN),
    "run_dead_binding.py": "if False:\n    MOVED = %s\nrunpy.run_path(MOVED, run_name='__main__')\n" % OWN_JOIN,
    "run_two_bindings.py": "if os.path.isfile('flag'):\n    MOVED = %s\nelse:\n    MOVED = os.path.join(ROOT, 'other.py')\n"
                           "runpy.run_path(MOVED, run_name='__main__')\n" % OWN_JOIN,
    "run_unknown_callee.py": "runpy.run_path(%s, run_name='__main__')\ngetattr(runpy, 'run_path')(%s)\n"
                             % (OWN_JOIN, OWN_JOIN),
    "run_subprocess.py": "import subprocess\nrunpy.run_path(%s, run_name='__main__')\n"
                         "subprocess.run(['python3', 'other.py'])\n" % OWN_JOIN,
    "run_use_before_binding.py": "runpy.run_path(MOVED, run_name='__main__')\nMOVED = %s\n" % OWN_JOIN,
    "run_called_before_binding.py": "def main():\n    runpy.run_path(MOVED, run_name='__main__')\n\n\nmain()\n"
                                    "MOVED = %s\n" % OWN_JOIN,
    "run_patched_runpy.py": "runpy.run_path = lambda *arguments, **options: None\n"
                            "runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_patched_join.py": "os.path.join = lambda *parts: 'elsewhere.py'\nrunpy.run_path(%s, run_name='__main__')\n"
                           % OWN_JOIN,
    "run_rebound_sys.py": "sys = None\nrunpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_conditional_target.py": "if os.path.isfile('flag'):\n    MOVED = %s\nrunpy.run_path(MOVED, run_name='__main__')\n"
                                 % OWN_JOIN,
    "run_genexp_target.py": "runpy.run_path(%s, run_name='__main__')\n"
                            "ITEMS = (item for item in [runpy.run_path(os.path.join(ROOT, 'other.py'))])\n" % OWN_JOIN,
    "run_default_target.py": "def helper(target=runpy.run_path(os.path.join(ROOT, 'other.py'))):\n    return target\n\n\n"
                             "runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_decorator_target.py": "@runpy.run_path(os.path.join(ROOT, 'other.py'))\ndef helper():\n    return None\n\n\n"
                               "runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_after_return.py": "def main():\n    return\n    runpy.run_path(%s, run_name='__main__')\n\n\nmain()\n" % OWN_JOIN,
    "run_aliased_patch.py": "PATH = os.path\nPATH.join = lambda *parts: 'elsewhere.py'\n"
                            "runpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_os_as_sys.py": "import os as sys\nrunpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_wildcard_os.py": "from os import *\nMOVED = %s\nexec(open(MOVED).read())\n" % OWN_JOIN,
    "run_open_options.py": "OPTIONS = {}\nexec(open(%s, **OPTIONS).read())\n" % OWN_JOIN,
    "run_exec_globals.py": "exec(open(%s).read(), {})\n" % OWN_JOIN,
    "run_open_write_mode.py": "MOVED = %s\nexec(open(MOVED, 'w').read())\n" % OWN_JOIN,
    "run_open_plus_mode.py": "MOVED = %s\nexec(open(MOVED, 'r+').read())\n" % OWN_JOIN,
    "run_compile_write_mode.py": "MOVED = %s\nexec(compile(open(MOVED, 'w').read(), 'runner', 'exec'))\n" % OWN_JOIN,
    "run_standalone_print.py": "print()\nrunpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_standalone_open.py": "open()\nrunpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_return_in_if.py": "def main():\n    if True:\n        return\n    runpy.run_path(%s, run_name='__main__')\n\n\n"
                           "main()\n" % OWN_JOIN,
    "run_type_params.py": "def helper[T]():\n    return\n\n\nrunpy.run_path(%s, run_name='__main__')\n" % OWN_JOIN,
    "run_call_needs_argument.py": "def helper(target):\n    runpy.run_path(%s, run_name='__main__')\n\n\nhelper()\n"
                                  % OWN_JOIN,
    "run_join_trailing_slash.py": "runpy.run_path(os.path.join(ROOT, '.process', 'project', 'tests', "
                                  "os.path.basename(os.path.join(__file__, ''))), run_name='__main__')\n",
    "run_name_rebound.py": "__name__ = 'unused'\nif __name__ == '__main__':\n    runpy.run_path(%s, run_name='__main__')\n"
                           % OWN_JOIN,
    "run_guard_extra_argument.py": "import sys\nMOVED = %s\nif not os.path.isfile(os.path.realpath(MOVED, 'strict')):\n"
                                   "    sys.exit(1)\nrunpy.run_path(MOVED, run_name='__main__')\n" % OWN_JOIN,
    "run_compile_unbound_name.py": "MOVED = %s\nexec(compile(open(MOVED).read(), LABEL, 'exec'))\n" % OWN_JOIN,
    "run_mutual_recursion.py": "def ping():\n    pong()\n\n\ndef pong():\n    ping()\n"
                               "    runpy.run_path(%s, run_name='__main__')\n\n\npong()\n" % OWN_JOIN,
    "run_through_symlink.py": "MOVED = os.path.realpath(os.path.join(ROOT, '.process', 'project', 'link', '..', 'tests', "
                              "os.path.basename(__file__)))\nrunpy.run_path(MOVED, run_name='__main__')\n",
}
NEEDS_PYTHON_3_12 = ("run_type_params.py",)


class Symlink(str):
    """A file content that write() commits as a symbolic link to this text."""


# The tracked symlink run_through_symlink.py walks through: link/.. is decoy/, so realpath reaches decoy/tests/.
SYMLINK_FILES = {
    ".process/project/link": Symlink("../../decoy/inner"),
    "decoy/inner/keep.md": "# the link's target directory\n",
    "decoy/tests/run_through_symlink.py": "print('decoy')\n",
}
NOT_READ_FORWARDER =".process/evidence/issue-1/forward.sh"
UNDECODABLE = b"\x89PNG\r\n\x1a\n\xff\xfe\x00\x01\x80\x81"
AWKWARD_TEXT = "a | pipe, a `tick`, a back\\slash\nand a second line"

BASE_FILES = {
    ".process/README.md": "# Kit\n",
    ".process/project.json": "{}\n",
    ".process/roles/x.md": "# Role\n",
    ".process/scripts/tool.py": "print('tool')\n",
    ".process/scripts/tests/run_alpha.py": DOUBLE_QUOTED_FORWARDER,
    ".process/scripts/tests/test_beta.py": SINGLE_QUOTED_FORWARDER,
    ".process/scripts/tests/test_gamma.py": IMPORTER,
    ".process/scripts/tests/verify.py": DOUBLE_QUOTED_FORWARDER,
    ".process/project/tests/verify.py": "print('verify')\n",
    ".process/adapters/verify.py": "import verify\nverify.main()\n",
    ".process/scripts/tests/fixtures/merge-replay-cases.json": "[]\n",
    ".process/project/tests/run_alpha.py": "print('alpha')\n",
    ".process/project/tests/test_beta.py": "print('beta')\n",
    ".process/project/tests/test_gamma.py": "def main():\n    pass\n",
    ".process/project/qa.md": "# QA notes\n",
    ".process/project/tool.py": "print('project tool')\n",
    ".process/adapters/claude/hooks/tests/cases-p999.json": "[]\n",
    ".process/adapters/claude/hooks/tests/cases-999.json": "[]\n",
    ".process/evidence/issue-1/run.tar.gz": "archive\n",
    ".process/plans/issue-1.json": "{}\n",
    ".claude/scripts/tests/run_alpha.py": DOUBLE_QUOTED_FORWARDER,
    "README.md": "# Outside the kit\n",
}

BASE_DATA = {
    "rules": [
        {"id": "P", "glob": ".process/project.json", "class": "project.json", "dest": "stays"},
        {"id": "R1", "glob": ".process/plans/**", "class": "project-specific", "dest": ".process-records/plans/**"},
        {"id": "R2", "glob": ".process/evidence/**", "class": "project-specific",
         "dest": ".process-records/evidence/**"},
        {"id": "R5", "glob": ".process/project/tests/**", "class": "project-specific", "dest": "tools/tests/**"},
        {"id": "R6", "glob": ".process/project/*", "class": "project-specific", "dest": "tools/*"},
        {"id": "K1", "glob": ".process/README.md", "class": "kit", "dest": "stays"},
        {"id": "K5", "glob": ".process/adapters/**", "class": "kit", "dest": "stays"},
        {"id": "K7", "glob": ".process/roles/**", "class": "kit", "dest": "stays"},
        {"id": "K8", "glob": ".process/scripts/**", "class": "kit", "dest": "stays"},
    ],
    "exceptions": [
        {"path": ".process/adapters/claude/hooks/tests/cases-999.json", "class": "project-specific",
         "new": "tools/tests/hooks/cases-999.json", "reason": "records a project command"},
        {"path": ".process/scripts/tests/fixtures/merge-replay-cases.json", "class": "project-specific",
         "new": "tools/tests/fixtures/merge-replay-cases.json", "reason": "recorded replay outcomes"},
        {"path": ".process/project/qa.md", "class": "project-specific", "new": ".process-records/notes/qa.md",
         "reason": "process note"},
    ],
    "delegateRule": {
        "scope": ".process/", "exclude": ".process/project/", "files": ["*"],
        "runs": ".process/project/tests/{basename}", "disposition": DISPOSITION,
    },
    "extractions": [
        {"id": "N-qa", "path": ".process/project/qa.md",
         "kitRule": {"file": ".process/README.md", "section": "Layout"}, "key": "notes"},
    ],
}

EXPECTED = {
    ".process/README.md": {"class": "kit", "new": ".process/README.md", "origin": "rule:K1"},
    ".process/project.json": {"class": "project.json", "new": ".process/project.json", "origin": "rule:P"},
    ".process/roles/x.md": {"class": "kit", "new": ".process/roles/x.md", "origin": "rule:K7"},
    ".process/scripts/tool.py": {"class": "kit", "new": ".process/scripts/tool.py", "origin": "rule:K8"},
    ".process/scripts/tests/run_alpha.py": {
        "class": "project-specific", "new": None, "origin": "delegate", "disposition": DISPOSITION,
        "runner": ".process/project/tests/run_alpha.py", "runnerNew": "tools/tests/run_alpha.py"},
    ".process/scripts/tests/test_beta.py": {
        "class": "project-specific", "new": None, "origin": "delegate", "disposition": DISPOSITION,
        "runner": ".process/project/tests/test_beta.py", "runnerNew": "tools/tests/test_beta.py"},
    ".process/scripts/tests/test_gamma.py": {
        "class": "kit", "new": ".process/scripts/tests/test_gamma.py", "origin": "rule:K8"},
    ".process/scripts/tests/verify.py": {
        "class": "project-specific", "new": None, "origin": "delegate", "disposition": DISPOSITION,
        "runner": ".process/project/tests/verify.py", "runnerNew": "tools/tests/verify.py"},
    ".process/project/tests/verify.py": {
        "class": "project-specific", "new": "tools/tests/verify.py", "origin": "rule:R5"},
    ".process/adapters/verify.py": {"class": "kit", "new": ".process/adapters/verify.py", "origin": "rule:K5"},
    ".process/scripts/tests/fixtures/merge-replay-cases.json": {
        "class": "project-specific", "new": "tools/tests/fixtures/merge-replay-cases.json", "origin": "exception",
        "reason": "recorded replay outcomes"},
    ".process/project/tests/run_alpha.py": {
        "class": "project-specific", "new": "tools/tests/run_alpha.py", "origin": "rule:R5"},
    ".process/project/tests/test_beta.py": {
        "class": "project-specific", "new": "tools/tests/test_beta.py", "origin": "rule:R5"},
    ".process/project/tests/test_gamma.py": {
        "class": "project-specific", "new": "tools/tests/test_gamma.py", "origin": "rule:R5"},
    ".process/project/qa.md": {
        "class": "project-specific", "new": ".process-records/notes/qa.md", "origin": "exception",
        "reason": "process note", "extractions": [
            {"id": "N-qa", "kitRule": {"file": ".process/README.md", "section": "Layout"}, "key": "notes"}]},
    ".process/project/tool.py": {"class": "project-specific", "new": "tools/tool.py", "origin": "rule:R6"},
    ".process/adapters/claude/hooks/tests/cases-p999.json": {
        "class": "kit", "new": ".process/adapters/claude/hooks/tests/cases-p999.json", "origin": "rule:K5"},
    ".process/adapters/claude/hooks/tests/cases-999.json": {
        "class": "project-specific", "new": "tools/tests/hooks/cases-999.json", "origin": "exception",
        "reason": "records a project command"},
    ".process/evidence/issue-1/run.tar.gz": {
        "class": "project-specific", "new": ".process-records/evidence/issue-1/run.tar.gz", "origin": "rule:R2"},
    ".process/plans/issue-1.json": {
        "class": "project-specific", "new": ".process-records/plans/issue-1.json", "origin": "rule:R1"},
}


def commands(pin):
    """The five rendered regeneration and comparison commands for PR 2900 and the inventory's emitted pin."""
    return [
        "mkdir -p .plans",
        "python3 -I -B move_map.py json --sha %s > .plans/move-map.json" % pin,
        "python3 -I -B move_map.py render .plans/move-map.json --pr 2900 > .plans/move-map-section.md",
        "gh pr view 2900 --json body --jq .body > .plans/pr-body.md",
        "python3 -I -B move_map.py check .plans/pr-body.md .plans/move-map.json",
    ]


def git(repo, *arguments):
    """Run git in repo with a neutral identity and no hooks, failing the test on error."""
    command = ["git", "-C", repo, "-c", "user.name=move-map", "-c", "user.email=move-map@example.invalid",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(arguments)
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(arguments), result.stderr))
    return result.stdout.strip()


def write(folder, files):
    for path, content in files.items():
        full = os.path.join(folder, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if isinstance(content, Symlink):
            os.symlink(content, full)
            continue
        with open(full, "wb" if isinstance(content, bytes) else "w") as handle:
            handle.write(content)


def generator(*arguments, cwd=None):
    return subprocess.run([sys.executable, "-I", "-B", GENERATOR] + list(arguments), capture_output=True,
                          text=True, cwd=cwd)


class SyntheticRepository(unittest.TestCase):
    """A temporary git repository whose first commit is the pin, and its data file."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = temporary.name
        self.repo = os.path.join(self.folder, "repo")
        self.data_file = os.path.join(self.folder, "data.json")

    def build(self, extra=None, drop=()):
        files = {path: content for path, content in BASE_FILES.items() if path not in drop}
        files.update(extra or {})
        os.makedirs(self.repo)
        git(self.repo, "init", "-q")
        write(self.repo, files)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "pin")
        self.pin = git(self.repo, "rev-parse", "HEAD")
        return self.pin

    def data(self, change=None):
        data = copy.deepcopy(BASE_DATA)
        data["pin"] = self.pin
        if change:
            change(data)
        with open(self.data_file, "w") as handle:
            json.dump(data, handle)
        return data

    def json_run(self, *extra):
        return generator("json", "--repo", self.repo, "--data", self.data_file, *extra)

    def inventory(self, change=None):
        self.data(change)
        result = self.json_run()
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    def assert_fails(self, change, *names):
        self.data(change)
        result = self.json_run()
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        for name in names:
            self.assertIn(name, result.stderr)
        return result.stderr

    def save(self, name, content):
        path = os.path.join(self.folder, name)
        with open(path, "w") as handle:
            handle.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def rendered(self, inventory_path):
        result = generator("render", inventory_path, "--pr", "2900")
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout

    def check(self, body, inventory):
        return generator("check", self.save("body.md", body), self.save("checked.json", inventory),
                         "--repo", self.repo)


def entries_by_old(inventory):
    return {entry["old"]: entry for entry in inventory["entries"]}


def without(data, section, key, value):
    data[section] = [item for item in data[section] if item[key] != value]


def exception(data, path):
    return next(item for item in data["exceptions"] if item["path"] == path)


def forwarders(forms):
    """Each form as a forwarder under .process/scripts/tests/ with its same-basename project runner present."""
    files = {}
    for name, body in forms.items():
        files[".process/scripts/tests/" + name] = FORWARDER_HEAD + body
        files[".process/project/tests/" + name] = "print('runner')\n"
    return files


class ClassificationTests(SyntheticRepository):
    """Criterion 1: one classification per pinned path, destinations or dispositions, and extracted rules."""

    def test_01_every_pinned_path_once_with_a_class_and_origin(self):
        self.build()
        write(self.repo, {".process/roles/later.md": "# committed after the pin\n"})
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "after the pin")
        write(self.repo, {".process/roles/untracked.md": "# work tree only\n"})
        entries = self.inventory()["entries"]
        self.assertEqual(sorted(path for path in BASE_FILES if path.startswith(".process/")),
                         [entry["old"] for entry in entries])
        for entry in entries:
            self.assertIn(entry["class"], ("kit", "project.json", "project-specific"), entry["old"])
            self.assertTrue(entry["origin"] in ("delegate", "exception") or entry["origin"].startswith("rule:"))

    def test_02_project_specific_destination_or_delegate_disposition(self):
        self.build()
        for entry in self.inventory()["entries"]:
            if entry["origin"] == "delegate":
                self.assertEqual((None, DISPOSITION), (entry["new"], entry["disposition"]), entry["old"])
                self.assertTrue(entry["runner"].startswith(".process/project/tests/"), entry["old"])
            elif entry["class"] == "project-specific":
                self.assertIsNotNone(entry["new"], entry["old"])
            else:
                self.assertEqual(entry["old"], entry["new"])
        self.assert_fails(lambda data: exception(data, ".process/project/qa.md").update(new=None),
                          ".process/project/qa.md")
        self.assert_fails(lambda data: exception(data, ".process/project/qa.md").update(disposition=DISPOSITION),
                          ".process/project/qa.md")

    def test_03_extractions_name_kit_rule_and_key(self):
        self.build()
        self.assertEqual(EXPECTED[".process/project/qa.md"]["extractions"],
                         entries_by_old(self.inventory())[".process/project/qa.md"]["extractions"])
        changes = [
            lambda extraction: extraction.pop("key"),
            lambda extraction: extraction.update(key=""),
            lambda extraction: extraction.update(key="notes\n"),
            lambda extraction: extraction["kitRule"].pop("section"),
            lambda extraction: extraction["kitRule"].update(section="   "),
            lambda extraction: extraction["kitRule"].update(file=".process/project/tool.py"),
        ]
        for change in changes:
            self.assert_fails(lambda data: change(data["extractions"][0]), "N-qa")


class CoverageTests(SyntheticRepository):
    """Criterion 2: exact coverage both ways, missing, duplicate and stale entries, and delegate discovery."""

    def test_04_exact_coverage_field_by_field(self):
        self.build()
        actual = entries_by_old(self.inventory())
        self.assertEqual(set(EXPECTED), set(actual))
        for path, expected in EXPECTED.items():
            self.assertEqual(dict(expected, old=path), actual[path], path)

    def test_05_missing_path_fails_naming_it(self):
        self.build()
        self.assert_fails(lambda data: without(data, "rules", "id", "R6"), "missing", ".process/project/tool.py")

    def test_05a_rule_with_null_destination_fails_naming_its_path(self):
        self.build()
        self.assert_fails(lambda data: next(rule for rule in data["rules"] if rule["id"] == "R6").update(dest=None),
                          "R6", ".process/project/tool.py")

    def test_06_duplicates_fail_naming_the_path(self):
        self.build()
        self.assert_fails(lambda data: data["rules"].append(
            {"id": "K8b", "glob": ".process/scripts/*", "class": "kit", "dest": "stays"}),
            "duplicate", ".process/scripts/tool.py")
        self.assert_fails(lambda data: data["exceptions"].append(copy.deepcopy(data["exceptions"][0])),
                          "duplicate", ".process/adapters/claude/hooks/tests/cases-999.json")
        self.assert_fails(lambda data: data["exceptions"].append(
            {"path": ".process/scripts/tests/run_alpha.py", "class": "project-specific",
             "new": "tools/tests/run_alpha.py", "reason": "x"}), "duplicate", ".process/scripts/tests/run_alpha.py")
        self.assert_fails(lambda data: exception(data, ".process/project/qa.md").update(new="tools/tool.py"),
                          "duplicate", "tools/tool.py")

    def test_07_stale_entries_fail_naming_them(self):
        self.build()
        self.assert_fails(lambda data: data["exceptions"].append(
            {"path": ".process/project/gone.md", "class": "project-specific", "new": "tools/gone.md",
             "reason": "x"}), "stale", ".process/project/gone.md")
        self.assert_fails(lambda data: data["rules"].append(
            {"id": "K10", "glob": ".process/workflows/**", "class": "kit", "dest": "stays"}), "stale", "K10")
        self.assert_fails(lambda data: data["extractions"][0].update(path=".process/project/gone.md"),
                          "stale", "N-qa")
        self.assert_fails(lambda data: data["exceptions"].append(
            {"path": ".process/project/tool.py", "class": "project-specific", "new": "tools/tool.py",
             "reason": "x"}), "stale", ".process/project/tool.py")

    def test_08_delegates_discovered_from_pinned_source(self):
        self.build(extra={".process/scripts/tests/run_delta.py": DOUBLE_QUOTED_FORWARDER})
        self.assert_fails(None, "dangling", ".process/scripts/tests/run_delta.py")
        shutil.rmtree(self.repo)
        self.build()
        entries = entries_by_old(self.inventory())
        delegates = sorted(old for old, entry in entries.items() if entry["origin"] == "delegate")
        self.assertEqual([".process/scripts/tests/run_alpha.py", ".process/scripts/tests/test_beta.py",
                          ".process/scripts/tests/verify.py"], delegates)
        for old in delegates:
            name = os.path.basename(old)
            self.assertEqual((None, ".process/project/tests/" + name, "tools/tests/" + name),
                             (entries[old]["new"], entries[old]["runner"], entries[old]["runnerNew"]))
        self.assertEqual("rule:K8", entries[".process/scripts/tests/test_gamma.py"]["origin"])
        self.assertEqual(("kit", "rule:K5"), (entries[".process/adapters/verify.py"]["class"],
                                             entries[".process/adapters/verify.py"]["origin"]))

    def test_08d_only_runner_named_and_python_blobs_are_read(self):
        # A non-Python blob not named like a runner holds a forwarder: read, it would fail json as dangling.
        self.build(extra={NOT_READ_FORWARDER: DOUBLE_QUOTED_FORWARDER,
                          ".process/scripts/tests/blob.bin": UNDECODABLE,
                          ".process/project/tests/blob.bin": UNDECODABLE})
        entries = entries_by_old(self.inventory())
        self.assertEqual(("project-specific", "rule:R2"), (entries[NOT_READ_FORWARDER]["class"],
                                                           entries[NOT_READ_FORWARDER]["origin"]))
        self.assertEqual(("kit", "rule:K8"), (entries[".process/scripts/tests/blob.bin"]["class"],
                                             entries[".process/scripts/tests/blob.bin"]["origin"]))

    def test_08c_forwarder_to_a_decoy_root_stays_ordinary(self):
        decoy = "MOVED = os.path.join(ROOT, 'decoy', 'project', 'tests', os.path.basename(__file__))\n" \
                "runpy.run_path(MOVED, run_name='__main__')\n"
        files = forwarders({"run_decoy.py": decoy})
        files["decoy/project/tests/run_decoy.py"] = "print('decoy')\n"
        self.build(extra=files)
        matching = [entry for entry in self.inventory()["entries"]
                    if entry["old"] == ".process/scripts/tests/run_decoy.py"]
        self.assertEqual([{"old": ".process/scripts/tests/run_decoy.py", "class": "kit",
                           "new": ".process/scripts/tests/run_decoy.py", "origin": "rule:K8"}], matching)

    def test_08a_forms_running_their_own_runner_are_delegates(self):
        self.build(extra=forwarders(DELEGATE_FORMS))
        entries = entries_by_old(self.inventory())
        for name in DELEGATE_FORMS:
            with self.subTest(name):
                entry = entries[".process/scripts/tests/" + name]
                self.assertEqual(("delegate", None, ".process/project/tests/" + name, "tools/tests/" + name),
                                 (entry["origin"], entry["new"], entry.get("runner"), entry.get("runnerNew")), name)

    def test_08b_calls_running_another_target_are_not_delegates(self):
        files = forwarders(NON_DELEGATE_FORMS)
        files[".process/project/tests/run_other.py"] = "print('other')\n"
        files.update(SYMLINK_FILES)
        self.build(extra=files)
        entries = entries_by_old(self.inventory())
        for name in NON_DELEGATE_FORMS:
            with self.subTest(name):
                if name in NEEDS_PYTHON_3_12 and sys.version_info < (3, 12):
                    self.skipTest("%s uses syntax Python %d.%d can't parse, so it can't show the whitelist rejecting it"
                                  % (name, sys.version_info[0], sys.version_info[1]))
                old = ".process/scripts/tests/" + name
                self.assertEqual({"old": old, "class": "kit", "new": old, "origin": "rule:K8"}, entries[old], name)


class RenderCheckTests(SyntheticRepository):
    """Criterion 3: the PR-body section expands back to the same inventory."""

    def setUp(self):
        super().setUp()
        self.build()
        self.inventory_data = self.inventory()
        self.inventory_path = self.save("move-map.json", self.inventory_data)
        self.body = self.rendered(self.inventory_path)

    def assert_check_fails(self, body, inventory, *names):
        result = self.check(body, inventory)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        for name in names:
            self.assertIn(name, result.stderr)

    def replace_line(self, starts, new_line):
        lines = self.body.splitlines(True)
        matching = [index for index, line in enumerate(lines) if line.startswith(starts)]
        self.assertEqual(1, len(matching), starts)
        lines[matching[0]] = new_line
        return "".join(lines)

    def line(self, starts):
        return next(line for line in self.body.splitlines(True) if line.startswith(starts))

    def test_10_rendered_body_passes_check(self):
        result = self.check("Intro\n\n" + self.body + "\nOutro\n", self.inventory_data)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_10a_any_cell_text_round_trips(self):
        def awkward(data):
            exception(data, ".process/project/qa.md")["reason"] = AWKWARD_TEXT
            data["extractions"][0]["kitRule"]["section"] = AWKWARD_TEXT
        inventory = self.inventory(awkward)
        body = self.rendered(self.save("awkward.json", inventory))
        result = self.check(body, inventory)
        self.assertEqual(0, result.returncode, result.stderr)
        edited = copy.deepcopy(inventory)
        entries_by_old(edited)[".process/project/qa.md"]["reason"] = AWKWARD_TEXT.replace("\n", " ")
        self.assert_check_fails(body, edited, ".process/project/qa.md", "reason")

    def test_11_edited_body_fails_naming_it(self):
        hook = ".process/adapters/claude/hooks/tests/cases-999.json"
        self.assert_check_fails(self.replace_line("| `%s`" % hook, ""), self.inventory_data, hook)
        changed = self.line("| `.process/project/qa.md`").replace(".process-records/notes/qa.md",
                                                                   ".process-records/notes/qa2.md")
        self.assert_check_fails(self.replace_line("| `.process/project/qa.md`", changed), self.inventory_data,
                                ".process/project/qa.md", "new")
        self.assert_check_fails(self.body.replace(self.pin, "0" * 40), self.inventory_data, "pin")
        changed = self.line("| N-qa |").replace("notes", "noteFolder")
        self.assert_check_fails(self.replace_line("| N-qa |", changed), self.inventory_data, "N-qa", "key")
        self.assert_check_fails(self.replace_line("| R6 |", ""), self.inventory_data, ".process/project/tool.py")
        unmarked = self.body.replace("<!-- move-map:begin -->", "").replace("<!-- move-map:end -->", "")
        self.assert_check_fails(unmarked, self.inventory_data, "section")

    def test_11a_edited_delegates_fail_naming_them(self):
        rule = self.line("`delegate-rule:")
        self.assert_check_fails(self.replace_line("`delegate-rule:", rule.replace(
            "runs=.process/project/tests/{basename}", "runs=.process/project/{basename}")),
            self.inventory_data, "delegate-rule", "runs")
        self.assert_check_fails(self.replace_line("`delegate-rule:", rule.replace("count=3", "count=4")),
                                self.inventory_data, "delegate-rule", "count")
        self.assert_check_fails(self.replace_line("`delegate-rule:", rule.replace("count=3", "count=fifteen")),
                                self.inventory_data, "delegate-rule", "count")
        self.assert_check_fails(self.replace_line("| `.process/scripts/tests/run_alpha.py`", ""),
                                self.inventory_data, ".process/scripts/tests/run_alpha.py")
        self.assertIn(", files=*, ", rule)
        self.assert_check_fails(self.replace_line("`delegate-rule:", rule.replace(
            ", files=*, ", ", files=run_*.py|test_*.py, ")), self.inventory_data, "delegate-rule", "files")

    def test_11c_rendered_verify_row_expands_to_its_json_mapping(self):
        old = ".process/scripts/tests/verify.py"
        row = "| `%s` | `.process/project/tests/verify.py` | `tools/tests/verify.py` | %s |\n" % (old, DISPOSITION)
        self.assertEqual(row, self.line("| `%s`" % old))
        self.assertEqual(dict(EXPECTED[old], old=old), entries_by_old(self.inventory_data)[old])
        self.assert_check_fails(self.replace_line("| `%s`" % old, row.replace("`tools/tests/verify.py`",
                                                                               "`tools/tests/verify2.py`")),
                                self.inventory_data, old, "runnerNew")

    def test_11b_duplicate_body_rows_fail_naming_them(self):
        rows = (("| `.process/scripts/tests/run_alpha.py`", ".process/scripts/tests/run_alpha.py"),
                ("| `.process/project/qa.md`", ".process/project/qa.md"), ("| R6 |", "R6"), ("| N-qa |", "N-qa"))
        for starts, name in rows:
            with self.subTest(name):
                line = self.line(starts)
                self.assert_check_fails(self.replace_line(starts, line + line), self.inventory_data, "duplicate",
                                        name)

    def test_11d_body_needs_exactly_one_marker_pair_in_order(self):
        write(self.repo, {".process/roles/later.md": "# committed after the pin\n"})
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "later")
        later = self.json_run("--sha", "HEAD")
        self.assertEqual(0, later.returncode, later.stderr)
        self.assertNotEqual(self.pin, json.loads(later.stdout)["pin"])
        second = self.rendered(self.save("later.json", later.stdout))
        begin, end = "<!-- move-map:begin -->", "<!-- move-map:end -->"
        bodies = {
            "appended section": (self.body + "\n" + second, ("more than one begin marker", "more than one end marker")),
            "duplicated begin": (self.body.replace(begin, begin + "\n" + begin), ("more than one begin marker",)),
            "duplicated end": (self.body.replace(end, end + "\n" + end), ("more than one end marker",)),
            "out of order": (self.body.replace(begin, "\0").replace(end, begin).replace("\0", end), ("out of order",)),
        }
        for label, (body, names) in bodies.items():
            with self.subTest(label):
                self.assert_check_fails(body, self.inventory_data, "section", *names)
        result = self.check(self.body, self.inventory_data)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_12_edited_inventory_fails_naming_the_path(self):
        edited = copy.deepcopy(self.inventory_data)
        next(entry for entry in edited["entries"] if entry["old"] == ".process/roles/x.md")["class"] = \
            "project-specific"
        self.assert_check_fails(self.body, edited, ".process/roles/x.md", "class")

    def test_12a_duplicate_inventory_entry_fails_naming_it(self):
        edited = copy.deepcopy(self.inventory_data)
        edited["entries"].append(copy.deepcopy(entries_by_old(edited)[".process/roles/x.md"]))
        self.assert_check_fails(self.body, edited, "duplicate", ".process/roles/x.md")

    def test_12b_deleted_field_fails_naming_the_path_and_field(self):
        edited = copy.deepcopy(self.inventory_data)
        del entries_by_old(edited)[".process/scripts/tests/run_alpha.py"]["new"]
        self.assert_check_fails(self.body, edited, ".process/scripts/tests/run_alpha.py", "field new")

    def test_13_commands_are_literal_and_run_in_a_fresh_checkout(self):
        expected = commands(self.pin)
        self.assertRegex(self.pin, r"\A[0-9a-f]{40}\Z")
        for command in expected:
            self.assertIn(command + "\n", self.body)
        block = self.body[self.body.index(expected[0]):self.body.index(expected[-1]) + len(expected[-1])]
        self.assertNotRegex(block, r"<[^>\s]*>|\$")
        self.assertEqual(2, generator("render", self.inventory_path).returncode)
        os.makedirs(os.path.join(self.repo, "tools"))
        shutil.copy(GENERATOR, os.path.join(self.repo, "move_map.py"))
        shutil.copy(self.data_file, os.path.join(self.repo, "tools", "move_map_data.json"))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "generator after the pin")
        fresh = tempfile.TemporaryDirectory()
        self.addCleanup(fresh.cleanup)
        checkout = os.path.join(fresh.name, "checkout")
        git(fresh.name, "clone", "-q", self.repo, checkout)
        self.assertEqual(self.pin, git(checkout, "rev-parse", "HEAD~1"))
        self.assertFalse(os.path.exists(os.path.join(checkout, ".plans")))
        synthetic_json = expected[1].replace(" json ", " json --repo %s --data %s " % (
            checkout, os.path.join(checkout, "tools", "move_map_data.json")))
        script = "set -e\n%s\n%s\n%s\n" % (expected[0], synthetic_json, expected[2])
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=checkout)
        self.assertEqual(0, result.returncode, result.stderr)
        for name in ("move-map.json", "move-map-section.md"):
            self.assertGreater(os.path.getsize(os.path.join(checkout, ".plans", name)), 0, name)

    def test_13b_symbolic_head_pins_the_resolved_commit(self):
        result = self.json_run("--sha", "HEAD")
        self.assertEqual(0, result.returncode, result.stderr)
        at_head = json.loads(result.stdout)
        self.assertEqual(self.pin, at_head["pin"])
        self.assertRegex(at_head["pin"], r"\A[0-9a-f]{40}\Z")
        body = self.rendered(self.save("head.json", at_head))
        write(self.repo, {".process/roles/later.md": "# committed after the pin\n"})
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "later")
        self.assertNotEqual(self.pin, git(self.repo, "rev-parse", "HEAD"))
        checked = self.check(body, at_head)
        self.assertEqual(0, checked.returncode, checked.stderr)
        result = self.json_run("--sha", self.pin)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(at_head["entries"], json.loads(result.stdout)["entries"])
        rendered_json = next(line for line in body.splitlines() if " json " in line)
        self.assertEqual(commands(self.pin)[1], rendered_json)
        workspace = os.path.join(self.folder, "workspace")
        os.makedirs(workspace)
        shutil.copy(GENERATOR, os.path.join(workspace, "move_map.py"))
        script = "set -e\n%s\n%s\n" % (commands(self.pin)[0], rendered_json.replace(
            " json ", " json --repo %s --data %s " % (self.repo, self.data_file)))
        ran = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=workspace)
        self.assertEqual(0, ran.returncode, ran.stderr)
        with open(os.path.join(workspace, ".plans", "move-map.json")) as handle:
            self.assertEqual(at_head, json.load(handle))

    def test_13a_saved_inventory_renders_and_checks_without_the_data_file(self):
        os.remove(self.data_file)
        body = self.rendered(self.inventory_path)
        result = self.check(body, self.inventory_data)
        self.assertEqual(0, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
