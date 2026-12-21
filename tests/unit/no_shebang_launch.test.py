"""No process of ours is started by exec'ing a `#!` file.

On macOS the kernel leaks 1 KiB (zone data.kalloc.1024) each time a `#!` file is exec'd by a process that has a
`#!`-started process in its own history (the taint is inherited through binaries and a re-exec); the machine panicked
from it after 14.5 days. Every launch of one of the kit's own scripts therefore names its interpreter
(`argv_for(path, ...)`, `/bin/sh path`, `python3 -B path`, `node path`). These tests fail on a launch that does not.

The rule, in the order the tests check it:
 1. Python launch sites. A list literal whose first element is a kit script (a string naming a shebang file of the kit,
    a name assigned from one, or a registered_program()/verifier_path() result) must start with `*argv_for(...)`.
 2. Shell strings, settings and instruction text written by the mod, the installer helpers and the runtime: a kit
    helper in command position must follow its interpreter.
 3. launchd and cron jobs: ProgramArguments / crontab lines start with an interpreter, never with a kit script.
 4. The copies of argv_for (scripts/launch_argv.py, the blocks in director/bin) equal the runtime's.
 5. The gateway's git shim starts github-git with its interpreter.
ALLOWED lists every exception and why."""
import ast
import os
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_FOLDERS = (".process/bin", ".process/scripts", ".process/adapters/codex/scripts", "director/bin")
PY_FOLDERS = (".process/runtime", ".process/scripts", ".process/bin", ".process/adapters", "director/bin")
KIT_CALLS = {"registered_program", "verifier_path", "installed_program"}

# (file, the first element's source) -> why that launch may name a kit script directly.
ALLOWED = {
    (".process/runtime/build_checks.py", "helper"): "a path inside the Linux worker container",
    (".process/runtime/settings.py", '"@process/scripts/pnpm-offline-check"'): "a matrix row's command word; qa-matrix starts it under heavy-lock",
    (".process/scripts/qa-matrix.py", '"@process/scripts/pnpm-offline-check"'): "a matrix row's command word; qa-matrix starts it under heavy-lock",
}


# Files whose text explains the bare launch they correct.
EXPLAINS = {".process/runtime/broker_launch.py": "its docstring describes the `#!` launch it corrects"}


def shebang_names():
    names = set()
    for folder in SCRIPT_FOLDERS:
        for path in (ROOT / folder).iterdir():
            if path.is_file() and path.read_bytes()[:2] == b"#!":
                names.add(path.name)
    return names


def named_kit_script(node, names, tainted):
    for part in ast.walk(node):
        if isinstance(part, ast.Constant) and isinstance(part.value, str) and re.search(r"(?:bin|scripts)/[\w.@-]+$", part.value):
            if part.value.rsplit("/", 1)[-1] in names:
                return True
        if isinstance(part, ast.Call):
            function = part.func.id if isinstance(part.func, ast.Name) else getattr(part.func, "attr", None)
            if function in KIT_CALLS:
                return True
        if isinstance(part, ast.Name) and part.id in tainted:
            return True
    return False


def python_files():
    for folder in PY_FOLDERS:
        for base, folders, files in os.walk(ROOT / folder):
            folders[:] = [name for name in folders if name not in ("tests", "__pycache__", ".process")]
            for name in files:
                path = Path(base) / name
                first = path.read_text(errors="replace").split("\n", 1)[0]
                if name.endswith(".py") or (first.startswith("#!") and "python" in first):
                    yield path


def unwrapped_launches():
    names, found = shebang_names(), []
    for path in python_files():
        text = path.read_text()
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for scope in [n for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef))]:
            nodes = list(ast.walk(scope))
            tainted = {target.id for node in nodes if isinstance(node, ast.Assign) and not isinstance(node.value, ast.List)
                       and named_kit_script(node.value, names, set()) for target in node.targets if isinstance(target, ast.Name)}
            for node in nodes:
                if not (isinstance(node, ast.List) and node.elts):
                    continue
                first = node.elts[0]
                if isinstance(first, ast.Starred) or (isinstance(first, ast.BinOp) and isinstance(first.op, ast.Mod)) \
                        or not named_kit_script(first, names, tainted):
                    continue
                snippet = ast.get_source_segment(text, first)
                found.append((str(path.relative_to(ROOT)), snippet, node.lineno))
    return sorted(set(found))


class NoShebangLaunchTests(unittest.TestCase):
    def test_every_python_launch_of_a_kit_script_names_its_interpreter(self):
        bare = [f"{path}:{line}: [{snippet}, ...]" for path, snippet, line in unwrapped_launches()
                if (path, snippet) not in ALLOWED]
        self.assertEqual(bare, [], "start these with *argv_for(...): a `#!` file started from a `#!`-started process leaks kernel memory")

    def test_the_allowlist_has_no_entry_that_no_longer_matches_a_launch(self):
        seen = {(path, snippet) for path, snippet, _ in unwrapped_launches()}
        self.assertEqual(sorted(set(ALLOWED) - seen), [])
        self.assertTrue(all(reason for reason in ALLOWED.values()))

    def test_shell_strings_and_instruction_text_name_the_interpreter(self):
        helper = (r"(?:\$HOME|~|\$\{HERDR_APP_HOME[^}]*\})[^\s\"'`)]*?/(?:\.process/bin/process[\w-]*|"
                  r"director/bin/(?:director-(?:start|ask|session|plan|automation|process-update)|claude-statusline|inference-server|"
                  r"agent-context|gpu-usage|codex-usage|usage-gate))")
        found = re.compile(helper)
        way = re.compile(r"(?:python3 -B|python3|/bin/sh|sh|bash|node)[\s\\\"]*$")
        files = [*sorted((ROOT / "mods/director/lib").glob("*.js")), ROOT / "director/agent-instructions.md",
                 *sorted((ROOT / ".process/runtime").glob("*.py")), *(f for f in (ROOT / "director/bin").iterdir() if f.is_file())]
        bare = []
        for path in files:
            text = path.read_text(errors="replace")
            for match in found.finditer(text):
                before = text[max(0, match.start() - 16):match.start()]
                line = text.count("\n", 0, match.start()) + 1
                shown = text[max(0, match.start() - 30):match.end() + 10].replace("\n", " ")
                if str(path.relative_to(ROOT)) in EXPLAINS:
                    continue
                if not way.search(before) and not re.search(r"(?:test -x|\[ -x|\[ -f|ls|cat|readTextFile\(|\+|\$\{|=|argv_for\(|expand\()\s*[\"']*$", before) \
                        and "const " not in before and not re.search(r"[A-Za-z]\"?$", before):
                    bare.append(f"{path.relative_to(ROOT)}:{line}: ...{shown}")
        self.maxDiff = None
        self.assertEqual(bare, [])

    def test_the_commands_setup_writes_into_settings_and_plists_name_the_interpreter(self):
        store = (ROOT / "mods/director/lib/store.js").read_text()
        self.assertIn('const STATUSLINE = "python3 -B ~/.config/herdr-app/director/bin/claude-statusline"', store)
        self.assertIn('const PLAN_HOOK = "python3 -B ~/.config/herdr-app/director/bin/director-plan claude-todos"', store)
        automation = (ROOT / "director/bin/director-automation").read_text()
        self.assertIn('"command":"python3 -B "+bare', automation)
        self.assertIn('"ProgramArguments": [py, "-B", me, "tick"]', automation)
        self.assertIn('"ProgramArguments": [sys.executable, os.path.abspath(__file__), "reconcile"]', (ROOT / "director/bin/inference-server").read_text())
        for path in python_files():
            for match in re.finditer(r'"ProgramArguments"\s*:\s*\[([^\]\n]+)', path.read_text()):
                self.assertRegex(match.group(1), r"^\s*(py|sys\.executable|\"/bin/sh\"|argv_for\(|\[\*argv_for)", f"{path}: {match.group(0)}")
        launch = (ROOT / ".process/runtime/broker_launch.py").read_text()
        self.assertIn('data["ProgramArguments"] = [*argv_for(current[0]), *current[1:]]', launch)

    def test_the_copies_of_argv_for_equal_the_runtimes(self):
        source = (ROOT / ".process/runtime/launch_argv.py").read_text()
        self.assertEqual((ROOT / ".process/scripts/launch_argv.py").read_text(), source)
        body = source[source.index("@functools.lru_cache"):].rstrip("\n")
        for name in ("director-start", "director-automation"):
            text = (ROOT / "director/bin" / name).read_text()
            start = text.index("# --- argv_for: a copy of")
            copy = text[text.index("\n", start) + 1:text.index("# --- end argv_for ---")].strip("\n")
            self.assertEqual(copy, body, name)

    def test_the_gateway_git_shim_and_train_bisect_start_their_python_by_name(self):
        shim = (ROOT / ".process/scripts/github-gateway/git").read_text()
        self.assertIn('exec python3 -B "$here/github-git" "$@"', shim)
        self.assertNotIn('exec "$here/github-git"', shim)
        self.assertIn('exec python3 -B "$(dirname "$0")/../bin/process" train-bisect', (ROOT / ".process/scripts/train-bisect").read_text())


if __name__ == "__main__":
    unittest.main()
