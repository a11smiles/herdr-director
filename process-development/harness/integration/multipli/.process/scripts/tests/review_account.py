"""Route native review clients to a disposable account for project adoption tests."""
import os
from functools import partial
from pathlib import Path
import sys


def account_command(home, script):
    bootstrap = ("import pwd,runpy,sys,types;home=sys.argv.pop(1);sys.argv=sys.argv[1:];"
                 "pwd.getpwuid=lambda uid:types.SimpleNamespace(pw_dir=home);"
                 "runpy.run_path(sys.argv[0],run_name='__main__')")
    return [sys.executable, "-IB", "-c", bootstrap, str(home), str(script)]


def account_interpreter(home):
    tools = home / "interpreters"
    tools.mkdir(parents=True, exist_ok=True)
    interpreter = tools / "python3"
    launcher = account_command(home, "")[:-1]
    interpreter.write_text("#!" + sys.executable + "\nimport os,sys\n"
        "args=sys.argv[1:]\ni=next((i for i,s in enumerate(args) if s.endswith('plan_review.py')),None)\n"
        "if i is None: os.execv(sys.executable,[sys.executable,*args])\n"
        "os.execv(sys.executable," + repr(launcher) + "+args[i:])\n")
    interpreter.chmod(0o755)
    return interpreter


def connect_fixture(repo, script, home):
    """Provide scripted broker responses. Leave direct harness calls independently observable."""
    bin_dir = home / ".process/bin"
    bin_dir.mkdir(parents=True)
    program = bin_dir / "process"
    program.write_text('''import hashlib,json,sys,time
from pathlib import Path
if sys.argv[1] not in ("native-review", "consume-review-permit"):
    raise SystemExit(5)
packet = json.load(sys.stdin)
subject = packet["subject"]
root = Path(sys.argv[sys.argv.index("--project")+1]).parent
decision = root/"fixture-allowed-candidate"
if sys.argv[1] == "consume-review-permit" and decision.exists() and decision.read_text()==subject["candidate"]:
    print(json.dumps({"status": "eligible"}))
    raise SystemExit(0)
if sys.argv[1] != "native-review":
    raise SystemExit(5)
if decision.exists() and decision.read_text()!=subject["candidate"]:
    print("Director decision required for this candidate",file=sys.stderr)
    raise SystemExit(5)
log = root/"fixture-review-requests"
with log.open("a") as stream:
    print(json.dumps(packet),file=stream)
override = root/"fixture-broker-reply"
if override.exists():
    sys.stdout.buffer.write(override.read_bytes())
    raise SystemExit(0)
refusal = root/"fixture-broker-refusal"
if refusal.exists():
    print(refusal.read_text(), file=sys.stderr)
    raise SystemExit(5)
if (root/"slow-review").exists():
    time.sleep(float((root/"slow-review").read_text() or 1))
queue = root/"queue"
index = min(len(log.read_text().splitlines()),len(list(queue.iterdir())))
reply = (queue/str(index)).read_text()
receipt = hashlib.sha256(json.dumps(subject,sort_keys=True).encode()).hexdigest()
print(json.dumps(dict(subject=subject,receipt=receipt,state="settled",text=reply,
                      actor=dict(harness="codex",model="fixture"))))
''')
    interpreter = account_interpreter(home)
    repo.env["PATH"] = str(interpreter.parent) + os.pathsep + repo.env["PATH"]
    repo.run = partial(repo.run, command=account_command(home,script))
    return Path(repo.root)/"fixture-review-requests"
