import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class OfflineCheckTests(unittest.TestCase):
    def test_uses_private_linked_store_and_preserves_failure_status(self):
        entry = Path(__file__).resolve().parents[2] / "kit/scripts/pnpm-offline-check"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache = root / "cache"
            for name in ("files", "index"):
                (cache / "v10" / name).mkdir(parents=True)
            fake = root / "pnpm"
            fake.write_text("""#!/bin/sh
set -eu
echo "$1" >> calls
if [ "$1" = install ]; then
    test "$CI" = true && test "$2 $3 $4" = "--offline --frozen-lockfile --store-dir"
    test "$(readlink "$5/v10/files")" = "$CACHE/v10/files"
    test "$(readlink "$5/v10/index")" = "$CACHE/v10/index"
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
            absent = subprocess.run([entry, "typecheck", root / "missing"], capture_output=True)
            self.assertNotEqual(absent.returncode, 0)
            self.assertIn(b"Missing worker dependency cache", absent.stderr)
