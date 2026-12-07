"""Run the shared runtime's tests from a clean checkout using its shipped payload."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite",choices=("unit","retained","integration","provider","offline","all"),default="offline")
    parser.add_argument("--case",action="append",default=[],metavar="MODULE.CLASS.METHOD",
                        help="run a named unit, integration, or provider case; may be repeated")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    if args.case and args.suite not in ("unit","integration","provider"):
        parser.error("--case requires a unit, integration, or provider suite")
    for case in args.case:
        if (not re.fullmatch(r"test_\w+\.[A-Za-z_]\w*\.test_\w+",case)
                or not (source/"tests"/args.suite/(case.split(".")[0]+".py")).is_file()):
            parser.error("unknown test case in "+args.suite+": "+case)
    with tempfile.TemporaryDirectory(prefix="process-tests-") as directory:
        root = Path(directory)
        shutil.copytree(source.parent/".process",root/"kit")
        shutil.copytree(source/"tests",root/"tests",ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        shutil.copytree(source/"packaging",root/"packaging")
        for helper in ("audit-executables.py","model-check.py"):
            shutil.copy2(source/helper,root/helper)
        home = root/"home"
        home.mkdir(mode=0o700)
        env = dict(PATH=os.environ["PATH"],HOME=str(home),PYTHONDONTWRITEBYTECODE="1",GIT_CONFIG_NOSYSTEM="1")
        def run(*command):
            subprocess.run(command,cwd=root,env=env,check=True)
        def case_command(suite):
            if args.case:
                return [sys.executable,"-B","-c",
                        "import sys, unittest; sys.path.insert(0,sys.argv.pop(1)); unittest.main(module=None)",
                        str(root/"tests"/suite),"-v",*dict.fromkeys(args.case)]
            return [sys.executable,"-B","-m","unittest","discover","-s","tests/"+suite,"-v"]
        if args.suite in ("unit","offline","all"):
            if not args.case:
                subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests",
                                "-p", "test_public_runner.py", "-v"], cwd=source, env=env, check=True)
            run(*case_command("unit"))
        if args.suite in ("integration","offline","all"):
            # Keep Docker Desktop's selected endpoint and installed builder available
            # inside the test home without copying credentials or desktop settings.
            env["DOCKER_HOST"] = os.environ.get("DOCKER_HOST") or subprocess.check_output(
                ["docker","context","inspect","--format","{{.Endpoints.docker.Host}}"],text=True).strip()
            plugins = subprocess.check_output(
                ["docker","info","--format","{{json .ClientInfo.Plugins}}"],text=True)
            builder = next((plugin["Path"] for plugin in json.loads(plugins)
                            if plugin["Name"] == "buildx"), None)
            if builder:
                plugin_dir = home/".docker/cli-plugins"
                plugin_dir.mkdir(parents=True)
                (plugin_dir/"docker-buildx").symlink_to(Path(builder).resolve(strict=True))
            run(*case_command("integration"))
        if args.suite in ("retained","offline","all"):
            bindings=json.loads((root/"kit/policy/executables.json").read_bytes())
            bound_suites = {case.removeprefix("retained.") for cases in bindings.values() for case in cases
                            if case.startswith("retained.")}
            # The Codex usage entry also has a direct unit binding. Its full suite still ships.
            codex_suites = {"loop-usage", "set-verdict"}
            carried = root / "tests/carried"
            for name in sorted(bound_suites | codex_suites):
                folder = carried / ("adapters/codex/scripts/tests" if name in codex_suites else "scripts/tests")
                run(sys.executable,"-IB",folder/("run_"+name.replace("-","_")+".py"))
        if args.suite in ("provider","all"):
            native = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", DISABLE_AUTOUPDATER="1",
                          DISABLE_INSTALLATION_CHECKS="1")
            subprocess.run(case_command("provider"),
                           cwd=root,env=native,check=True)


if __name__=="__main__":
    main()
