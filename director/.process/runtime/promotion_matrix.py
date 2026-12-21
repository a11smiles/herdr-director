"""Run the installed matrix supervisor against a captured promotion source."""
from pathlib import Path
import hashlib
import fcntl
import json
import os
import re
import runpy
import shutil
import signal
import sys
import subprocess
import tarfile
import tempfile

from .build_checks import run_container, wait_for_train
from .dispatch import Refused
from .worker import worker_argv
from .update import export_worker_payload
from .train_source import git
from .tracker import query
from .launch_argv import argv_for


START = """
set -eu
if [ -n "${PROCESS_MATRIX_JOB_ROOT:-}" ]; then
    cd "$PROCESS_MATRIX_JOB_ROOT"
    job=$(pwd -P)
    source="$job/train-source"
    kit="$job/process"
    bundle="$job/input.bundle"
    output="$job/result.tar"
    TMPDIR="$job/tmp"
    mkdir -m 700 "$TMPDIR"
    # Native project wrappers resolve the installed kit through the user's home.
    # Give them the captured payload in a fresh private home for this job.
    HOME="$TMPDIR/home"
    mkdir -m 700 "$HOME"
    ln -s "$kit" "$HOME/.process"
    export HOME
else
    source=/tmp/train-source
    kit=/process
    bundle=/input.bundle
    output=/result.tar
    TMPDIR=/var/tmp
fi
base_ref=$1 head_ref=$2 branch=$3 base=$4 head=$5 pr=$6 mode=$7 rows=$8
shift 8
git init --bare --quiet --template= "$source"
git -C "$source" fetch -q --no-tags "$bundle" "$base_ref:$base_ref" "$head_ref:$head_ref"
# A row's clone gets its origin tracking branch from the source's local branch.
git -C "$source" update-ref "refs/heads/$branch" "$base_ref"
export PROCESS_PROJECT_ROOT="$source" TMPDIR
# Installed tools read the project's fixture variable names from this location.
# The disconnected input is a bare repository, so publish its captured base policy.
mkdir "$PROCESS_PROJECT_ROOT/.process"
git -C "$source" show "$base:.process/project.json" > "$source/.process/project.json"
lease=
if [ -n "${PROCESS_MATRIX_JOB_ROOT:-}" ]; then
    # testEnvironment.supervisor of the base policy names a supervisor inside the repository (or @process/scripts/<name>);
    # a testEnvironment without one opts in to the kit's own scripts/test-environment; no testEnvironment, no lease.
    supervisor=$(python3 -IB -c '
import json, sys
with open(sys.argv[1]) as stream:
    found = json.load(stream).get("testEnvironment")
print("-" if not isinstance(found, dict) else found.get("supervisor", "@process/scripts/test-environment"))
' "$source/.process/project.json") || exit 2
    lease_path=
    case "$supervisor" in
        -) ;;
        @process/scripts/*) lease_path=$kit/scripts/${supervisor#@process/scripts/} ;;
        *) lease_path=$supervisor ;;
    esac
    entry=
    if [ -n "$lease_path" ]; then
        case "$lease_path" in
            /*) entry="100755 blob kit" ;;
            *) entry=$(git -C "$source" ls-tree "$base" -- "$lease_path") ;;
        esac
    fi
    if [ -n "$entry" ]; then
        needs_lease=$(python3 -IB -c '
import json, sys
with open(sys.argv[1]) as stream:
    fixture_rows = json.load(stream).get("matrixFixture", {}).get("rows", [])
selected = fixture_rows if sys.argv[2] == "train" else sys.argv[3].split(",")
print(int(bool(set(selected).intersection(fixture_rows))))
' "$source/.process/project.json" "$mode" "$rows")
        if [ "$needs_lease" = 1 ]; then
            case "$entry" in "100755 blob "*) ;; *) exit 2 ;; esac
            case "$lease_path" in
                /*) lease=$lease_path ;;
                *) git -C "$source" worktree add --quiet --detach "$job/lease-source" "$base"
                   lease="$job/lease-source/$lease_path" ;;
            esac
        fi
    fi
fi
# A script is started by naming its interpreter: a `#!` file started from a `#!`-started process leaks kernel memory on macOS.
run_script() {
    script=$1; shift
    case "$(head -n 1 "$script" 2>/dev/null)" in
        "#!"*python*) python3 -B "$script" "$@" ;;
        "#!"*node*) node "$script" "$@" ;;
        "#!"*bash*) bash "$script" "$@" ;;
        "#!"*) sh "$script" "$@" ;;
        *) "$script" "$@" ;;
    esac
}
measure_matrix() {
    if [ -z "$lease" ]; then
        bash "$kit/scripts/qa-matrix.sh" "$@"
        return
    fi
    # Let the project clean up a measured failure. Preserve its original matrix
    # status separately because the lease wrapper maps failed commands to its own exits.
    run_script "$lease" daily-merge --task "$pr" sh -c '
        record=$1
        shift
        rc=0
        "$@" || rc=$?
        case "$rc" in 0|1) echo "$rc" > "$record" ;; *) exit "$rc" ;; esac
    ' measure "$job/matrix-status" bash "$kit/scripts/qa-matrix.sh" "$@" || return 2
    rc=$(cat "$job/matrix-status") || return 2
    case "$rc" in 0|1) return "$rc" ;; *) return 2 ;; esac
}
status=0
if [ "$mode" = baseline ]; then
    git -C "$source" remote add origin "$source"
    measure_matrix --ref "$base" --rows "$rows" "$@" || status=$?
    set -- "$TMPDIR"/qa-matrix/ref-"$base"-*
elif [ "$mode" = probe ]; then
    git -C "$source" merge-base --is-ancestor "$base" "$head"
    git -C "$source" merge-base --is-ancestor "$head" "$head_ref"
    git -C "$source" update-ref "$head_ref" "$head"
    measure_matrix --offline-probe "$branch" "$base" "$head" "$pr" "$rows" "$@" || status=$?
    set -- "$TMPDIR/qa-matrix/pr-$pr-$head"
else
    measure_matrix --offline-train "$branch" "$base" "$head" "$pr" "$@" || status=$?
    set -- "$TMPDIR/qa-matrix/pr-$pr-$head"
fi
case "$status" in 0|1)
    [ "$#" -eq 1 ] && [ -f "$1/evidence.md" ] || exit 2
    # The fixture directory holds private credentials and recovery manifests.
    tar -C "$1" --exclude=./fixture -cf "$output" .
esac
exit "$status"
"""


def mount(path,target,readonly):
    path = str(path.resolve(strict=True))
    if any(c in path for c in (",", '"', "\n", "\r")):
        raise Refused("invalid promotion worker mount")
    return "type=bind,source="+path+",target="+target+(",readonly" if readonly else "")


PACKAGE_PREFIXES = ("/opt/homebrew", "/usr/local")  # Homebrew's two macOS prefixes; each is used only where it exists
DOTNET_ROOTS = ("/usr/local/share/dotnet", "/opt/homebrew/opt/dotnet/libexec", "/usr/share/dotnet")


def package_prefixes():
    """The package-manager prefixes present on this machine (those holding a Cellar), in PACKAGE_PREFIXES order."""
    return [prefix for prefix in PACKAGE_PREFIXES if os.path.isdir(prefix + "/Cellar")]


def dotnet_root():
    """The .NET install folder: the first DOTNET_ROOTS entry that exists, else the first (where the installer puts it)."""
    return next((root for root in DOTNET_ROOTS if os.path.isdir(root)), DOTNET_ROOTS[0])


def tool_path(*front, dotnet=True):
    """A PATH of `front`, each present package prefix's bin folder, the .NET folder when `dotnet`, then the system's."""
    folders = [*front, *(prefix + "/bin" for prefix in package_prefixes())]
    if dotnet:
        folders.append(dotnet_root())
    return ":".join([*folders, "/usr/bin", "/bin", "/usr/sbin"])


MATRIX_SCRATCH_BYTES = 3 * 1024**3
MATRIX_FILE_BYTES = 2 * 1024**3


def native_sandbox(job, slot_record, xcrun_cache, dependency_dirs):
    """Build the Seatbelt invocation from paths selected by the trusted supervisor."""
    def paths(kind, items):
        return " ".join(f"({kind} {json.dumps(str(path))})" for path in items)

    system = tuple(map(Path, (
        "/System", "/usr/bin", "/bin", "/usr/lib", "/usr/share", "/usr/libexec",
        "/private/etc", "/private/var/select", "/Library/Developer", "/Applications/Xcode.app/Contents",
        *(prefix + "/" + folder for prefix in package_prefixes() for folder in ("Cellar", "lib", "share", "opt", "bin")),
        dotnet_root(), "/dev/fd",
    )))
    readable = (*system, *dependency_dirs)
    parents = sorted({ancestor for entry in (*readable, job, slot_record, xcrun_cache)
                      for ancestor in entry.parents})
    openssl = ['(allow file-read* (regex #"^/(%s)/etc/openssl(@[0-9]+)?/openssl[.]cnf$"))'
               % "|".join(prefix.strip("/") for prefix in package_prefixes())] if package_prefixes() else []
    profile = [
        '(version 1)', '(deny default)', '(import "system.sb")',
        '(allow process-exec process-fork)', '(allow sysctl-read)',
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs") (sysctl-name-prefix "kern.procenv"))',
        '(allow signal (target same-sandbox))',
        f'(allow file-read* file-map-executable {paths("subpath", readable)})',
        f'(allow file-read-metadata {paths("literal", parents)})',
        f'(allow file-read* {paths("literal", [slot_record.parent, slot_record, "/Library/Preferences/com.apple.dt.Xcode.plist"])})',
        f'(allow file-read* (require-all {paths("literal", [xcrun_cache])} '
        '(process-attribute is-platform-binary) (process-path-regex #"^/usr/bin/(git|xcrun)$")))',
        *openssl,
        f'(allow file-read* file-write* file-map-executable {paths("subpath", [job])})',
        f'(deny file-write* {paths("subpath", [job / "process"])} '
        f'{paths("literal", [job / "input.bundle", job / "process-scanning.json"])})',
        '(allow file-read* (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom"))',
        '(allow file-write-data (literal "/dev/null"))',
    ]
    return ["/usr/bin/sandbox-exec", "-p", "\n".join(profile)]


def native_matrix_exec(job, executor, matrix_args):
    """Replace the admitted slot runner with the isolated, installed matrix command."""
    tools = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/test_slot.py"))
    slot = os.environ.get(tools["HELD"], "")
    if not tools["SLOT_NAME"].fullmatch(slot) or "TEST_SLOT_DIR" in os.environ:
        raise Refused("native matrix requires an issued test slot")
    folder = Path(tools["LOCK_DIR"].replace("<uid>", str(os.getuid()))).resolve()
    fd = tools["open_folder"](str(folder))
    try:
        if not tools["inside_a_held_slot"](fd, os.environ, tools["native_info"]()):
            raise Refused("native matrix requires an issued test slot")
    finally:
        os.close(fd)
    selected = subprocess.check_output(["/usr/bin/xcode-select", "--print-path"],
                                       env={"PATH": "/usr/bin:/bin"}, text=True, timeout=30)
    developer = Path(selected.strip()).resolve(strict=True)
    git_binary = developer / "usr/bin/git"
    if not git_binary.is_file() or not os.access(git_binary, os.X_OK):
        raise Refused("the selected Apple developer tools do not provide Git")
    (job / "tools/git").symlink_to(git_binary)
    cache = commissioned_dependencies(*executor)
    for name in ("store", "cache"):
        # macOS falls back to a regular copy when the workspace is on another volume.
        subprocess.run(["/bin/cp", "-cR", cache / name, job / name], check=True, timeout=600)
    nuget, wheels = cache / "nuget", cache / "wheels"
    user_tmp = subprocess.check_output(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], text=True).strip()
    prefix = native_sandbox(job, folder / (slot + ".runner"), (Path(user_tmp) / "xcrun_db").resolve(), (nuget, wheels))
    command = [*prefix, "/bin/sh", "-c", START, "promotion", *matrix_args]
    env = {
        "PATH": tool_path(f"{job}/tools"),
        "HOME": str(job / "home"), "TMPDIR": str(job / "exectmp") + "/",
        "XDG_RUNTIME_DIR": str(job / "exectmp"),
        tools["HELD"]: slot, "PROCESS_MATRIX_JOB_ROOT": str(job),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1",
        "DEVELOPER_DIR": str(developer),
        "DOTNET_ROOT": dotnet_root(), "DOTNET_CLI_HOME": str(job / "dotnet"),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1",
        "NUGET_PACKAGES": str(job / "packages"), "RestoreSources": str(nuget), "NuGetAudit": "false",
        "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(wheels), "PNPM_CONFIG_OFFLINE": "true",
        "PNPM_CONFIG_STORE_DIR": str(job / "store"), "PNPM_CONFIG_CACHE_DIR": str(job / "cache"),
        "PNPM_CONFIG_PM_ON_FAIL": "ignore", "CI": "1",
    }
    os.chdir(job)
    os.execve(prefix[0], command, env)


def matrix_image(config):
    if "matrixExecutor" not in config:
        return config["workerImage"]
    executor = config["matrixExecutor"]
    if (not isinstance(executor, dict) or executor.get("kind") != "macos"
            or not isinstance(executor.get("image"), str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", executor["image"])):
        raise Refused("invalid registered macOS matrix image")
    return executor["image"]


def commissioned_dependencies(slug, image):
    reason = "the registered native matrix requires a commissioned isolated executor"
    if not slug or not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise Refused(reason)
    home = Path.home().resolve()
    project = hashlib.sha256(slug.encode()).hexdigest()
    cache = home / ".process/state/projects" / project / "matrix-dependencies" / image[7:]
    def owner_directory(path):
        if (not path.is_dir() or path.is_symlink() or path.stat().st_mode & 0o022
                or path.stat().st_uid != os.getuid()):
            raise Refused(reason)
    for ancestor in reversed(cache.relative_to(home).parents):
        if ancestor != Path("."):
            path = home / ancestor
            path.mkdir(mode=0o700, exist_ok=True)
            owner_directory(path)
    names = ("store", "cache", "nuget", "wheels")
    with (cache.parent / ".install-lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.lexists(cache):
            with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
                package = Path(tmp) / "dependencies.tar.gz"
                copy_native_archive(image, package)
                staging = Path(tmp) / "inputs"
                staging.mkdir(mode=0o700)
                with tarfile.open(package, "r|gz") as archive:
                    for member in archive:
                        relative = Path(member.name)
                        if (relative.is_absolute() or ".." in relative.parts or not relative.parts
                                or relative.parts[0] not in names or not (member.isdir() or member.isreg())):
                            raise Refused("invalid native matrix dependency archive")
                        target = staging / relative
                        if member.isdir():
                            target.mkdir(mode=0o700, parents=True, exist_ok=True)
                        else:
                            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                            with target.open("xb") as output:
                                shutil.copyfileobj(archive.extractfile(member), output)
                                os.fchmod(output.fileno(), 0o700 if member.mode & 0o111 else 0o600)
                for name in names:
                    owner_directory(staging / name)
                staging.rename(cache)
        for path in (cache, *(cache / name for name in names)):
            owner_directory(path)
    return cache


def copy_native_archive(image, destination):
    """Read the native dependency archive from a stopped container with no host mounts."""
    create = subprocess.run(["docker","create","--pull=never","--network=none","--read-only",
                             "--cap-drop=ALL","--entrypoint=/bin/true",image],
                            capture_output=True,text=True,timeout=90)
    container = create.stdout.strip()
    if create.returncode or not re.fullmatch(r"[0-9a-f]{64}",container):
        raise Refused("the registered native matrix requires a commissioned isolated executor image")
    try:
        command = ["docker", "cp", container + ":/opt/process-matrix-dependencies.tar.gz", destination]
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as copy:
            size = 0
            # The admitted matrix job also enforces a two-hour overall deadline.
            for _ in range(12):
                try:
                    code = copy.wait(timeout=600)
                    break
                except subprocess.TimeoutExpired:
                    current = destination.stat().st_size if destination.is_file() else 0
                    if current <= size:
                        copy.kill()
                        raise Refused("the registered native matrix dependency transfer stalled")
                    size = current
            else:
                copy.kill()
                raise Refused("the registered native matrix dependency transfer exceeded two hours")
        if code or destination.is_symlink() or not destination.is_file():
            raise Refused("the registered native matrix image lacks its dependency archive")
    finally:
        subprocess.run(["docker","rm","--volumes",container],capture_output=True,check=True,timeout=60)


def scanning_receipt(slug,train,*,read=query,run=subprocess.run):
    fields = ["pr","view",str(train["pr"]),"--repo",slug,"--json","headRefOid,baseRefOid,headRepository"]
    def confirm():
        pr = read(fields)
        if (pr.get("headRefOid")!=train["head"] or pr.get("baseRefOid")!=train["base"] or
                (pr.get("headRepository") or {}).get("nameWithOwner","").casefold()!=slug.casefold()):
            raise Refused("hosted scanning checks belong to a different train revision")
    confirm()
    result = run(["gh","pr","checks",str(train["pr"]),"--repo",slug],capture_output=True,text=True,
                 stdin=subprocess.DEVNULL,timeout=90)
    confirm()
    if result.returncode not in (0,1,8) or not result.stdout.strip():
        raise Refused("hosted scanning check inventory is unavailable")
    return dict(pr=train["pr"],base=train["base"],head=train["head"],exit=result.returncode,output=result.stdout)


def matrix_storage(output):
    # Only the result file is writable on the host. Scratch pages can use the VM's
    # swap file within the worker's explicit memory-plus-swap budget.
    return ["--mount",mount(output,"/result.tar",False),
            f"--tmpfs=/var/tmp:rw,exec,nosuid,nodev,mode=1777,size={MATRIX_SCRATCH_BYTES}",
            f"--ulimit=fsize={MATRIX_FILE_BYTES}:{MATRIX_FILE_BYTES}", "--memory-swap=5g"]


def run_native_matrix(job, executor, policy, args):
    """Use the same captured inputs and result archive as the container entry."""
    if sys.platform != "darwin":
        raise Refused("the registered macOS matrix requires macOS")
    kit = export_worker_payload(Path(__file__).resolve().parents[1], job / "process")
    for name in ("exectmp", "home", "tools"):
        (job / name).mkdir(mode=0o700)
    registration = job / "registration"
    (registration / ".process").mkdir(parents=True)
    (registration / ".process/project.json").write_text(json.dumps(policy))
    bootstrap = (
        "import sys; from pathlib import Path; job=Path(sys.argv[1]); "
        "sys.path.insert(0,str(job/'process')); from runtime.promotion_matrix import native_matrix_exec; "
        "native_matrix_exec(job,sys.argv[2:4],sys.argv[4:])"
    )
    environment = dict(HOME=str(Path.home()), TMPDIR=str(job / "exectmp") + "/",
                       PATH=tool_path("/usr/local/bin", dotnet=False), PROCESS_PROJECT_ROOT=str(registration))
    if os.environ.get("DOCKER_HOST"):
        environment["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
    command = [*argv_for(kit / "scripts/test-slot"), "--same-group", sys.executable, "-IB", "-c", bootstrap,
               job, *executor, *args]
    with tempfile.TemporaryFile() as log, subprocess.Popen(
            command, cwd=registration, env=environment, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, start_new_session=True) as proc:
        try:
            code = wait_for_train(proc.wait,7200)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            except ProcessLookupError:
                pass
            raise
        log.seek(0)
        return code, log.read(2 * 1024**2)


def last_line(log):
    """The last line a run printed, on one line, for a refusal that names why the run ended."""
    text = log.decode(errors="replace") if isinstance(log,bytes) else str(log)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else "it printed nothing"


def snapshot_matrix(binding,source,train,image,rows,archive,*,baseline=False,prefix=None):
    """Return measured output for the exact source. Caller must reobserve the live PR."""
    executor = None
    if "matrixExecutor" in binding:
        if image != matrix_image(binding):
            raise Refused("verification requires the registered native matrix image")
        if not binding.get("slug"):
            raise Refused("the registered native matrix requires a commissioned isolated executor")
        executor = (binding["slug"], image)
    branch = binding["branch"]
    pr,base,head = train["pr"],train["base"],train["head"]
    if prefix is not None:
        if baseline or len(rows)!=1:
            raise Refused("a train prefix probe requires exactly one matrix row")
        head = prefix
    base_ref = "refs/remotes/origin/"+branch
    head_ref = f"refs/pull/{pr}/head"
    with tempfile.TemporaryDirectory(prefix="promotion-matrix-") as tmp:
        root = Path(tmp).resolve()
        policy = json.loads(git(source, "show", base+":.process/project.json"))
        hosted_mount = []
        if not baseline and any(entry.get("id") in rows and entry.get("command")==["gh","pr","checks","<pr number>"]
                                for entry in policy.get("matrix",[])):
            if head!=train["head"]:
                raise Refused("hosted scanning checks require the actual PR head")
            receipt = scanning_receipt(binding["slug"],train)
            scan = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/qa-matrix.py"))["scanning_result"]
            summary,status = scan(receipt["output"].splitlines())
            if status!="PASS":
                raise Refused("hosted scanning checks at "+head+": "+summary)
            captured = root/"process-scanning.json"
            captured.write_text(json.dumps(receipt))
            captured.chmod(0o444)
            hosted_mount = ["--mount",mount(captured,"/process-scanning.json",True)]
        bundle = root/"input.bundle"
        subprocess.run(["git","--no-replace-objects","-C",source,"bundle","create",bundle,base_ref,head_ref],
                       check=True,capture_output=True,timeout=300)
        bundle.chmod(0o444)
        output = root/"result.tar"
        output.touch()
        output.chmod(0o666)
        mode = "probe" if prefix is not None else "baseline" if baseline else "train"
        command = ["sh","-c",START,"promotion",base_ref,head_ref,branch,base,head,str(pr),mode,",".join(rows)]
        if executor is None:
            argv = worker_argv(image,command,matrix=True)
            pos = argv.index(image)
            kit = export_worker_payload(Path(__file__).resolve().parents[1], root/"worker-kit")
            argv[pos:pos] = ["--mount",mount(bundle,"/input.bundle",True),
                             "--mount",mount(kit,"/process",True),
                             "--mount",mount(kit,"/run/process-kit",True),
                             *hosted_mount,*matrix_storage(output)]
            code,log = run_container(argv,image,command,wait_timeout=7200)
        else:
            with output.open("rb") as original:
                code,log = run_native_matrix(root,executor,policy,command[4:])
                if output.is_symlink() or not os.path.samestat(os.fstat(original.fileno()), output.lstat()):
                    raise Refused("native matrix result file was replaced")
                if code in (0, 1):
                    if not os.fstat(original.fileno()).st_size:
                        raise Refused(f"native matrix returned no evidence (exit {code}, log {archive(log)})")
                    files,text = archive_evidence(original,archive)
        log_digest = archive(log)
        if code not in (0,1):
            # The matrix did not run: its own last line says why (too little free memory, an unreadable project file),
            # so the wait is named where it is reported instead of only in an archived log.
            raise Refused(f"promotion matrix could not measure the train (exit {code}, log {log_digest}): {last_line(log)}")
        if executor is None:
            files,text = archive_evidence(output,archive)
        results = measured_rows(text,dict(train,head=head),rows,baseline=baseline)
        return dict(pr=pr,base=base,head=base if baseline else head,image=image,exit=code,log=log_digest,files=files,rows=results)


def measured_rows(text,train,rows,*,baseline=False):
    parser = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/baseline-compare.py"))
    try:
        head,results = parser["parse_evidence"](text,rows,"evidence.md")
    except parser["Stop"] as error:
        raise Refused(str(error)) from error
    expected = train["base"] if baseline else train["head"]
    identity = [f"Commit {expected}."] if baseline else [f'PR {train["pr"]} at head {expected}.',f'Matrix from base {train["base"]}.']
    if head != expected or list(results) != rows or not rows or text.splitlines()[2:2+len(identity)] != identity:
        raise Refused("matrix evidence does not cover the expected PR, base, head and rows")
    return results


def archive_evidence(output,archive):
    files = {}
    report = None
    with tarfile.open(mode="r:", fileobj=output) if hasattr(output, "read") else tarfile.open(output, mode="r:") as package:
        for member in package:
            name = member.name.removeprefix("./")
            if name == "." and member.isdir():
                continue
            if (not name or Path(name).is_absolute() or ".." in Path(name).parts
                    or str(Path(name)) != name or name in files):
                raise Refused("invalid promotion evidence path")
            if member.isdir():
                continue
            if not member.isreg():
                raise Refused("promotion evidence must contain regular files")
            data = package.extractfile(member).read()
            files[name] = archive(data)
            if name == "evidence.md":
                report = data.decode()
    if report is None:
        raise Refused("promotion matrix result is missing")
    return files,report
