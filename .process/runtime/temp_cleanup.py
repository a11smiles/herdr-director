"""Remove what the process leaves behind once its work has ended.

Every temporary folder is removed by the code that made it when its work ends. A process that is killed removes
nothing, so the serving broker sweeps: temporary folders the process made that no live process uses, worker
containers that exited, and the working trees of worker turns that are finished. Nothing the process did not make
is ever touched: a folder is taken only by its name prefix, its owner and its place directly in the user's
temporary folder."""
import calendar
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
try:
    from .seat_yield import fault
except ImportError:
    # The host supervisor runs this file by its path, outside the package: the same words are made here.
    def fault(error):
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        place = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else "an unknown place"
        missed = " " + " ".join(str(error).split())[:80] if isinstance(error, LookupError) and str(error) else ""
        return f"{type(error).__name__}{missed} at {place}"


# The name prefixes of the temporary folders this kit makes. Nothing else in the temporary folder is considered.
PREFIXES=("process-hosted-","process-build-","process-review-","process-assess-","process-case-","process-scratch-",
          "process-train-record-","process-train-risk-","process-merged-train-","process-tests-","promotion-matrix-",
          "promotion-baseline-","promotion-probe-","train-screen-","train-assembly-","train-source-",
          "delivery-verdict-","review-trunk-","worker-key-","herdr-runtime-","delivery-check-","qa-gate-check-",
          "heavy-admission-","edit-issue-","record-exemption-","verify-train-","journal-key-","test-slots-",
          "set-status-tests-","run-checks-tests-","merge-replay-","queue-sim-","trunk-check-")
SCRATCH="process-scratch-"
RETIRED=("process-owners",)  # a record folder an earlier version of this module made
MARKER=".owner"
LABEL="process.kit=1"
IDLE,LEGACY_IDLE=30*60,2*60*60
FINISHED=30*60
UNKNOWN_TURN=24*60*60
INTERRUPTED=7*24*60*60
INTERVAL=600
SNAPSHOT="herdr-runtime-"
HOSTED="process-hosted-"
TESTS="process-tests-"  # the tree of one run of the kit's own tests
TEST_IDLE=60*60
RECORD_DAYS=366  # the ledger keeps its day files for good; a hosted turn's record is only needed to write its rows, and a collection can be asked for a year back


def temp_root():
    """The user's temporary folder: the only place a temporary folder is ever swept."""
    root=None
    if sys.platform=="darwin":
        try:
            root=os.confstr(65537)  # _CS_DARWIN_USER_TEMP_DIR, which Python does not name
        except (ValueError,OSError):
            root=None
    return Path(root or tempfile.gettempdir()).resolve()


def started(pid,*,run=subprocess.run):
    """When the process started, as ps prints it, or None when it is gone."""
    reply=run(["ps","-o","lstart=","-p",str(pid)],capture_output=True,text=True,timeout=15,env=dict(os.environ,LC_ALL="C"))
    return " ".join(reply.stdout.split()) or None


def installed_home():
    """The account's own process home, whatever HOME a test or a rehearsal sets."""
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)/".process"


def claim(folder):
    """Write who made `folder` inside it, for a folder whose layout is ours to add a file to."""
    try:
        (Path(folder)/MARKER).write_text(json.dumps(dict(pid=os.getpid(),started=started(os.getpid()),made=int(time.time()))))
    except Exception:
        pass  # an unmarked folder is still swept, by the slower rule for folders without a record


def mark_new_folders():
    """From now on every temporary folder this process makes in the temporary folder carries one of our prefixes
    and this process's id in its name, so a sweep knows it is ours and whether its maker still runs. Nothing is
    written into the folder or beside it."""
    if getattr(tempfile.mkdtemp,"process_marked",False):
        return
    plain=tempfile.mkdtemp
    def mkdtemp(suffix=None,prefix=None,dir=None):
        if dir is None:
            if prefix is None:
                prefix=SCRATCH
            if isinstance(prefix,str) and prefix.startswith(PREFIXES):
                prefix+=f"p{os.getpid()}-"
        return plain(suffix,prefix,dir)
    mkdtemp.process_marked=True
    mkdtemp.plain=plain
    tempfile.mkdtemp=mkdtemp


@contextlib.contextmanager
def ending_on_signals(signals=(signal.SIGTERM,signal.SIGHUP)):
    """A closed terminal or a stop request ends the work as an exit, so its folders are removed on the way out."""
    def end(number,frame):
        # The programs this one started end with it; waiting on one that never got the signal would hold the exit.
        with contextlib.suppress(OSError,ValueError,subprocess.SubprocessError):
            started_here=subprocess.run(["pgrep","-P",str(os.getpid())],capture_output=True,text=True,timeout=5).stdout.split()
            for child in started_here:
                with contextlib.suppress(OSError,ValueError):
                    os.kill(int(child),signal.SIGTERM)
        raise SystemExit(128+number)
    previous={}
    try:
        for number in signals:
            previous[number]=signal.signal(number,end)
    except ValueError:
        pass  # not the main thread: the caller's own handling stands
    try:
        yield
    finally:
        for number,handler in previous.items():
            with contextlib.suppress(ValueError,OSError):
                signal.signal(number,handler)


def keep_conversations(home,archive):
    """Move the controller transcripts out of a worker's temporary home before it is removed. Returns how many
    transcripts were moved. A transcript is never deleted with its folder."""
    source=Path(home)/".claude"/"projects"
    try:
        if source.is_symlink() or not source.is_dir() or not any(source.rglob("*.jsonl")):
            return 0
        target=Path(archive)/Path(home).name
        target.mkdir(parents=True,mode=0o700,exist_ok=True)
        count=sum(1 for _ in source.rglob("*.jsonl"))
        shutil.move(str(source),str(target/"projects"))
        return count
    except OSError as error:
        raise Kept("its transcripts could not be moved ("+fault(error)+")") from error


class Kept(Exception):
    """Why a folder stays."""


def processes(*,run=subprocess.run):
    """pid -> (start time, command line and environment) of every process ps shows this user."""
    flags=["-axww"]+(["-E"] if sys.platform=="darwin" else [])
    reply=run(["ps",*flags,"-o","pid=,lstart=,command="],capture_output=True,text=True,errors="replace",timeout=30,
              env=dict(os.environ,LC_ALL="C"))
    if reply.returncode:
        raise RuntimeError("the process list could not be read")
    rows={}
    for line in reply.stdout.splitlines():
        parts=line.split(None,6)
        if len(parts)>=6 and parts[0].isdigit():
            rows[int(parts[0])]=(" ".join(parts[1:6]),parts[6] if len(parts)>6 else "")
    if sys.platform.startswith("linux"):
        # ps prints no environment here: a process whose temporary folder or home is one of ours names it only there.
        for pid,(begun,command) in list(rows.items()):
            with contextlib.suppress(OSError):
                extra=Path(f"/proc/{pid}/environ").read_bytes()[:65536].replace(b"\0",b" ").decode(errors="replace")
                rows[pid]=(begun,command+" "+extra)
    return rows


def containers(*,run=subprocess.run):
    """(ids of running containers, their mount sources, exited containers as id -> (labels, mount sources, state,
    when it was made or ended in seconds))."""
    docker=shutil.which("docker")
    if not docker:
        return set(),"",{}
    listed=run([docker,"ps","-aq","--no-trunc"],capture_output=True,text=True,timeout=30)
    ids=listed.stdout.split()
    if listed.returncode:
        raise RuntimeError("the container list could not be read")
    if not ids:
        return set(),"",{}
    shape=('{{.Id}}\t{{.State.Status}}\t{{json .Config.Labels}}\t{{.Created}} {{.State.FinishedAt}}\t'
           '{{range .Mounts}}{{.Source}}\n{{end}}@@process-row@@')
    reply=run([docker,"inspect","--format",shape,*ids],capture_output=True,text=True,timeout=60)
    running,mounts,exited=set(),[],{}
    for block in reply.stdout.split("@@process-row@@"):
        fields=block.strip("\n").split("\t",4)
        if len(fields)<4:
            continue
        ident,status,labels,times=fields[:4]
        sources=fields[4] if len(fields)>4 else ""
        if status in ("exited","dead","created"):
            try:
                exited[ident]=(json.loads(labels) or {},[source for source in sources.split("\n") if source],status,
                               max((stamp(text) for text in times.split()),default=0))
            except ValueError:
                continue
        else:
            running.add(ident)
            mounts.append(sources)
    return running,"\n".join(mounts),exited


def stamp(text):
    """Docker's time as seconds, or 0 for the time it prints for something that has not happened."""
    found=re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)",text)
    if not found or text.startswith("0001"):
        return 0
    import calendar
    return calendar.timegm(tuple(map(int,found.groups()))+(0,0,0))


MADE_BY=re.compile(r"-p([0-9]+)-[^-]*$")


def began(text):
    """ps's start time as seconds, or None."""
    try:
        return time.mktime(time.strptime(text,"%a %b %d %H:%M:%S %Y"))
    except (ValueError,TypeError):
        return None


def maker_runs(folder,info,live):
    """True when the process that made the folder still runs, False when it is gone, None when nothing says who
    made it. A process id that another process took over later is not the maker."""
    try:
        marker=folder/MARKER
        record=None if marker.is_symlink() else json.loads(marker.read_text())
        if isinstance(record,dict) and isinstance(record.get("pid"),int):
            return (live.get(record["pid"]) or (None,))[0]==record.get("started")
    except (OSError,ValueError):
        pass
    named=MADE_BY.search(folder.name)
    if not named:
        return None
    start=began((live.get(int(named.group(1))) or (None,))[0])
    return start is not None and start<=getattr(info,"st_birthtime",info.st_ctime)+2


def idle_seconds(folder,now,*,depth=1,limit=20000):
    """Seconds since the folder or anything in it down to `depth` levels last changed. At most `limit` entries are
    read; a folder too large to read through counts as changed now."""
    latest=folder.lstat().st_mtime
    level,seen=[folder],0
    for _ in range(depth):
        below=[]
        for place in level:
            with contextlib.suppress(OSError), os.scandir(place) as entries:
                for entry in entries:
                    seen+=1
                    if seen>limit:
                        return 0
                    with contextlib.suppress(OSError):
                        latest=max(latest,entry.stat(follow_symlinks=False).st_mtime)
                        if entry.is_dir(follow_symlinks=False):
                            below.append(entry.path)
        level=below
    return now-latest


def verdict(folder,now,live,running,mounts):
    """None when the folder may go, else why it stays."""
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid():
        return "not a folder of this user"
    name=folder.name
    if any(name in command for _,command in live.values()) or name in mounts:
        return "a live process or container uses it"
    known=maker_runs(folder,info,live)
    if known:
        return "its maker is running"
    if name.startswith(HOSTED):
        with contextlib.suppress(OSError):
            if (folder/"cid").read_text().strip() in running:
                return "its worker container is running"
    if known is None and name.startswith(SNAPSHOT):
        # A kit snapshot made before owner records existed: its process loads code from it and names it nowhere.
        # It was made in the first moments of that process, so one made as a live kit process started is kept.
        born=getattr(info,"st_birthtime",info.st_ctime)
        kit=str(Path.home()/".process")
        for begun,command in live.values():
            if kit in command:
                start=began(begun)
                if start is not None and -10<=born-start<=600:
                    return "a live kit process started when it was made"
    tests=name.startswith(TESTS)
    # A run of the tests writes deep inside its tree and may run for an hour: its tree is read three levels down,
    # and one that changed within the hour is a run under way whoever started it.
    idle=idle_seconds(folder,now,depth=3 if tests else 1)
    limit=LEGACY_IDLE if known is None else IDLE
    if tests:
        limit=max(limit,TEST_IDLE)
    if idle<limit:
        return f"changed {int(idle//60)} minutes ago"
    return None


def size_kb(path,*,run=subprocess.run):
    try:
        reply=run(["du","-sk",str(path)],capture_output=True,text=True,timeout=300)
        return int(reply.stdout.split()[0])
    except (OSError,ValueError,IndexError,subprocess.SubprocessError):
        return 0


def remove(path):
    """Remove a folder of ours, including files a worker left unwritable. Never follows a link."""
    def retry(function,target,error):
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(target),0o700)
            os.chmod(target,0o700)
        with contextlib.suppress(OSError):
            function(target)
    shutil.rmtree(path,onerror=retry)
    if os.path.lexists(path):
        raise OSError("not removed")


def sweep_temp(root,archive,*,now=None,dry=False,live=None,docker=None,measure=size_kb):
    """Remove our temporary folders nothing uses any more. Returns (removed rows, kept rows); a row is
    (name, kilobytes or reason)."""
    root=Path(root)
    now=time.time() if now is None else now
    live=processes() if live is None else live
    running,mounts,_=containers() if docker is None else docker
    removed,kept=[],[]
    with os.scandir(root) as entries:
        names=sorted(entry.name for entry in entries if entry.name.startswith(PREFIXES))
    for name in names:
        folder=root/name
        try:
            if folder.is_symlink():
                kept.append((name,"a link"))
                continue
            reason=verdict(folder,now,live,running,mounts)
            if reason:
                kept.append((name,reason))
                continue
            size=measure(folder)
            if not dry:
                if name.startswith(HOSTED):
                    keep_conversations(folder,archive)
                remove(folder)
            removed.append((name,size))
        except Kept as held:
            kept.append((name,str(held)))
        except OSError as error:
            kept.append((name,"could not be read or removed ("+fault(error)+")"))
    for name in RETIRED:
        old=root/name
        with contextlib.suppress(OSError):
            if not dry and not old.is_symlink() and old.is_dir() and old.lstat().st_uid==os.getuid():
                remove(old)
    return removed,kept


def under(sources,roots):
    """Whether a mount comes from a folder only this installation makes: a worker turn's area, or one of our
    temporary folders directly in the temporary folder."""
    for source in sources:
        path=source.replace("/private/var/","/var/",1)
        for root in roots:
            base=str(root).replace("/private/var/","/var/",1)
            if path.startswith(base+"/") and (root.name=="workers" or path[len(base)+1:].startswith(PREFIXES)):
                return True
    return False


def ours(labels,sources,roots,*,project=None,state="exited",at=0,now=None):
    """Whether a container that does not run is one this broker may remove. It is when it mounts a folder of this
    installation (the temporary folder's own folders, this project's worker turns), or names this project in its
    labels. One that carries the kit's label and mounts folders elsewhere belongs to another installation or to a run
    of the tests, and is never taken. One of ours is taken a pass after it ended, so the step that ran it has read
    its exit status and its log; one with the label and no mount at all, and one that was made and has not started
    yet (a build makes its container first and starts it a moment later), only half an hour on."""
    now=time.time() if now is None else now
    labelled=labels.get("process.kit")=="1"
    named=project is not None and project in (labels.get("process.worker.project"),labels.get("process.project"))
    foreign=[value for key,value in labels.items() if key in ("process.worker.project","process.project") and value!=project]
    age=now-at
    if under(sources,roots) or (labelled and named):
        return age>=(FINISHED if state=="created" else INTERVAL)
    return labelled and not sources and not foreign and age>=FINISHED


def sweep_containers(roots,*,project=None,dry=False,docker=None,run=subprocess.run,now=None):
    """Remove this broker's worker containers that exited, and unused volumes that name its project. Returns the ids
    removed. A container or a volume of another installation, another project or a run of the tests stays."""
    _,_,exited=containers(run=run) if docker is None else docker
    gone=[ident for ident,row in sorted(exited.items())
          if ours(row[0],row[1],roots,project=project,state=row[2] if len(row)>2 else "exited",
                  at=row[3] if len(row)>3 else 0,now=now)]
    tool=shutil.which("docker")
    if not tool:
        return []
    if gone and not dry:
        run([tool,"rm","-v",*gone],capture_output=True,text=True,timeout=120)
    volumes=[]
    if project:
        volumes=run([tool,"volume","ls","-q","--filter","dangling=true","--filter","label="+LABEL,
                     "--filter","label=process.project="+project],capture_output=True,text=True,timeout=30).stdout.split()
    if volumes and not dry:
        run([tool,"volume","rm",*volumes],capture_output=True,text=True,timeout=120)
    return gone+volumes


def moved_on(tree,action):
    """Whether a development turn that delivered no head left its tree on another commit than the one it started
    on: commits nobody has. Read from the tree's own files; no command runs inside it. A tree that cannot be read
    counts as moved on."""
    start=action.get("inputHead")
    if action.get("stage")!="development" or action.get("head") or action.get("workChecked") or not isinstance(start,str):
        return False
    def text(path,size=8<<20):
        info=os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size>size:
            raise OSError("not a plain file")
        with open(path,errors="replace") as handle:
            return handle.read()
    try:
        store=tree/".git"
        head=text(store/"HEAD").strip()
        if head.startswith("ref: "):
            name=head[5:].strip()
            if ".." in name.split("/") or name.startswith("/"):
                return True
            try:
                head=text(store/name).strip()
            except OSError:
                rows=[line.split() for line in text(store/"packed-refs").splitlines()]
                head=next(row[0] for row in rows if len(row)==2 and row[1]==name)
        return head!=start
    except (OSError,StopIteration):
        return True


def needed_turns(state):
    """The worker turns whose working tree a Task still needs although the turn has ended."""
    needed=set()
    for task in state.get("tasks",{}).values():
        for field in ("active","interruptedWorker","artifact"):
            if isinstance(task.get(field),str):
                needed.add(task[field])
    return needed


def sweep_turns(root,prefix,state,*,now=None,dry=False,mounts="",measure=size_kb):
    """Remove the working tree and the delivered packs of worker turns that are finished. The turn's grant, its
    signed reports and its verified commits stay. Returns (turn, kilobytes) rows."""
    root=Path(root)
    now=time.time() if now is None else now
    needed=needed_turns(state)
    # A turn that ended without delivering a head may hold commits nobody has kept yet (scope_amendment.keep_ended
    # looks at it once and marks it): its tree stays until it has been looked at.
    from .scope_amendment import unkept
    unread={(unkept(state,key,task) or {}).get("id") for key,task in state.get("tasks",{}).items()}
    rows=[]
    if not root.is_dir():
        return rows
    for area in sorted(root.glob(prefix+"*")):
        ident=area.name[len(prefix):]
        action=state.get("actions",{}).get(ident)
        try:
            if area.is_symlink() or not area.is_dir() or ident in needed or area.name in mounts:
                continue
            if action is None:
                if now-area.lstat().st_mtime<UNKNOWN_TURN:
                    continue
            else:
                ended=now-(action.get("settledAt") or area.lstat().st_mtime)
                # An interrupted turn's tree is what its recovery reads; one no Task names any more goes after a week.
                if action.get("status")!="settled" or ended<(INTERRUPTED if action.get("disposition")=="interrupted" else FINISHED):
                    continue
            parts=[]
            tree=area/"checkout"
            # Commits a turn made and never delivered exist nowhere else: such a tree stays a week, like the tree
            # of an interrupted turn.
            lost=action is not None and tree.is_dir() and ended<INTERRUPTED and moved_on(tree,action)
            if tree.is_dir() and not tree.is_symlink() and ident not in unread and not lost:
                parts.append(tree)
            box=area/"outbox"
            if box.is_dir() and not box.is_symlink():
                # A pack is read once, into the verified commits beside it. A turn that delivered none never needs it.
                parts.extend(pack for pack in box.glob("*.pack") if not pack.is_symlink()
                             and ((area/("verified-"+pack.stem+".git")).is_dir() or (action or {}).get("head")!=pack.stem))
            size=0
            for part in parts:
                size+=measure(part)
                if not dry:
                    remove(part) if part.is_dir() else part.unlink()
            if parts:
                rows.append((ident,size))
        except OSError as error:
            print(f"Cleanup of worker turn {ident[:12]} pending: {fault(error)}",file=sys.stderr,flush=True)
    return rows


def sweep_snapshots(folder,*,now=None,dry=False,live=None,measure=size_kb):
    """Remove the code snapshots of kit processes that have ended. A process removes its own on the way out; one that
    was killed, or a broker that left for a restart, does not. A snapshot stays while its maker runs or any live
    process names it. Returns (removed rows, kept rows) like sweep_temp."""
    folder=Path(folder)
    now=time.time() if now is None else now
    live=processes() if live is None else live
    removed,kept=[],[]
    try:
        with os.scandir(folder) as entries:
            names=sorted(entry.name for entry in entries)
    except OSError:
        return removed,kept
    for name in names:
        made=folder/name
        try:
            if made.is_symlink():
                kept.append((name,"a link"))
                continue
            reason=verdict(made,now,live,set(),"")
            if reason:
                kept.append((name,reason))
                continue
            size=measure(made)
            if not dry:
                remove(made)
            removed.append((name,size))
        except OSError as error:
            kept.append((name,"could not be read or removed ("+fault(error)+")"))
    return removed,kept


def sweep_turn_records(folder,*,now=None,dry=False):
    """Remove the day files of hosted turn records older than RECORD_DAYS. Anything else in the folder, a link, or a
    file that cannot be removed stays. Returns the day files removed."""
    now=time.time() if now is None else now
    removed=[]
    try:
        with os.scandir(folder) as entries:
            names=sorted(entry.name for entry in entries if entry.is_file(follow_symlinks=False))
    except OSError:
        return removed
    for name in names:
        match=re.fullmatch(r"([0-9]{4})-([0-9]{2})-([0-9]{2})\.jsonl",name)
        try:
            day=calendar.timegm((int(match[1]),int(match[2]),int(match[3]),0,0,0)) if match else None
            if day is None or now-day<RECORD_DAYS*86400:
                continue
            if not dry:
                os.unlink(Path(folder)/name)
            removed.append(name)
        except (OSError,OverflowError,ValueError):
            continue
    return removed


def sweep(cfg,state,*,dry=False,root=None,snapshots=None,hosted=None,records=None):
    """One pass over everything the process may have left. Returns a summary."""
    if snapshots is None and hosted is None and root is None:
        # The snapshots of the installed kit's own processes and the folders of its hosted workers: the account's,
        # whatever HOME this process was given.
        snapshots=installed_home()/"state"/"snapshots"
        hosted=installed_home()/"state"/"hosted"
        records=installed_home()/"state"/"hosted-turns"
    root=temp_root() if root is None else Path(root)
    archive=Path(cfg["witness"]).parent/"recovered-conversations"
    live,docker=processes(),containers()
    removed,kept=sweep_temp(root,archive,dry=dry,live=live,docker=docker)
    if snapshots is not None:
        gone,stay=sweep_snapshots(snapshots,dry=dry,live=live)
        removed,kept=removed+gone,kept+stay
    if hosted is not None and Path(hosted).is_dir() and not Path(hosted).is_symlink():
        # A hosted worker's own folder, by the rules it had in the temporary folder: its transcripts are kept first.
        gone,stay=sweep_temp(hosted,archive,dry=dry,live=live,docker=docker)
        removed,kept=removed+gone,kept+stay
    if records is not None:
        sweep_turn_records(records,dry=dry)
    turns=[]
    workers=cfg.get("checkoutRoot")
    if workers:
        import hashlib
        prefix=hashlib.sha256(cfg["project"].encode()).hexdigest()+"-"
        turns=sweep_turns(workers,prefix,state,dry=dry,mounts=docker[1])
    gone=sweep_containers([root,*([Path(workers)] if workers else [])],project=cfg.get("project"),dry=dry,docker=docker)
    return dict(folders=removed,kept=kept,turns=turns,containers=gone)


def summary(result):
    """The one line a pass logs, or None when it removed nothing."""
    count=len(result["folders"])+len(result["turns"])
    if not count and not result["containers"]:
        return None
    size=(sum(row[1] for row in result["folders"])+sum(row[1] for row in result["turns"]))/1048576
    text=f"Cleaned {count} folders ({size:.1f} GB)"
    if result["containers"]:
        text+=f" and {len(result['containers'])} exited worker containers or volumes"
    return text


class Sweeper:
    """The serving broker's cleanup: one pass at start, then one every ten minutes, off the serving loop."""
    def __init__(self,cfg,store,*,clock=time.monotonic,interval=INTERVAL,run=sweep):
        self.cfg,self.store,self.clock,self.interval,self.run=cfg,store,clock,interval,run
        self.next=0
        self.thread=None

    def poll(self):
        now=self.clock()
        if now<self.next or (self.thread and self.thread.is_alive()):
            return
        self.next=now+self.interval
        try:
            state=self.store.read()[1]  # read on the serving loop: the journal is not shared between threads
        except Exception as error:
            print(f"Cleanup pending: {fault(error)}: {str(error)[:200]}",file=sys.stderr,flush=True)
            return
        self.thread=threading.Thread(target=self.once,args=(state,),name="temp-cleanup",daemon=True)
        self.thread.start()

    def once(self,state):
        try:
            home=installed_home()
            if not Path(self.cfg["witness"]).resolve().is_relative_to(home.resolve()):
                return  # a rehearsal or a test broker shares the temporary folder and never sweeps it
            # Brokers of several projects share the temporary folder: one sweeps at a time.
            with open(home/"state/cleanup.lock","a") as lock:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except OSError:
                    return
                line=summary(self.run(self.cfg,state))
            if line:
                print(line,file=sys.stderr,flush=True)
        except Exception as error:  # cleanup never stops the broker
            print(f"Cleanup pending: {fault(error)}: {str(error)[:200]}",file=sys.stderr,flush=True)

    def close(self):
        if self.thread:
            self.thread.join(timeout=5)

