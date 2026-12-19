import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class OfflineCheckTests(unittest.TestCase):
    def test_train_alias_uses_the_same_readonly_helper_as_the_existing_worker_path(self):
        from unittest.mock import patch
        from kit.runtime.build_checks import isolated_command
        with tempfile.TemporaryDirectory() as folder, patch("kit.runtime.build_checks.run_container") as run:
            image = "sha256:" + "0" * 64
            for entry in ("@process/scripts/pnpm-offline-check", "/run/process-kit/scripts/pnpm-offline-check"):
                isolated_command(image, [entry, "build", "/opt/example-store"], Path(folder))
            first, second = run.call_args_list
            self.assertEqual(first, second)
            argv, _, cmd = first.args
            self.assertEqual(cmd, ["/run/process-kit/scripts/pnpm-offline-check", "build", "/opt/example-store"])
            self.assertTrue(any(arg.endswith(",target=" + cmd[0] + ",readonly") for arg in argv))

    def test_uses_private_linked_store_and_preserves_failure_status(self):
        entry = Path(__file__).resolve().parents[2] / "kit/scripts/pnpm-offline-check"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache = root / "cache with spaces"
            for name in ("files", "index"):
                (cache / "v10" / name).mkdir(parents=True)
            fake = root / "pnpm"
            fake.write_text("""#!/bin/sh
set -eu
echo "$1" >> calls
if [ "$1" = install ]; then
    test "$CI" = true && test "$2 $3 $4" = "--offline --frozen-lockfile --store-dir"
    test "$5/v10/files" -ef "$CACHE/v10/files"
    test "$5/v10/index" -ef "$CACHE/v10/index"
    echo "$5" > store
    exit "$INSTALL_RESULT"
fi
test "$1 $2" = "run typecheck"
exit 7
""")
            fake.chmod(0o700)
            env = dict(os.environ, PATH=str(root)+os.pathsep+os.environ["PATH"], CACHE=str(cache))
            for result, expected, calls in (("0", 7, ["install", "run"]), ("8", 8, ["install"])):
                (root / "calls").write_text("")
                run = subprocess.run([entry, "typecheck", cache], cwd=root, env=dict(env, INSTALL_RESULT=result))
                self.assertEqual(run.returncode, expected)
                self.assertEqual((root / "calls").read_text().splitlines(), calls)
                self.assertFalse(Path((root / "store").read_text().strip()).exists())
            for arguments in (["typecheck", cache.name], ["typecheck"]):
                run = subprocess.run([entry, *arguments], cwd=root,
                                     env=dict(env, INSTALL_RESULT="0", PROCESS_PNPM_STORE=cache.name))
                self.assertEqual(run.returncode, 7)
            absent = subprocess.run([entry, "typecheck", root / "missing"], capture_output=True)
            self.assertNotEqual(absent.returncode, 0)
            self.assertIn(b"Missing worker dependency cache", absent.stderr)
