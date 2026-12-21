"""Maintain one project-owned stall-check deadline across process and machine restarts."""
import hashlib
import subprocess

from .dispatch import Refused, check_epoch
from .herdr import owned_session
from .journal import Conflict, turns


def next_minute(now):
    return (now // 60 + 1) * 60


def policy(binding):
    settings = binding["project"].get("director",{}).get("settings",{})
    values = [settings.get("stallCheckMinutes",15),settings.get("stallMinutes",30)]
    if any(type(value) is not int or value <= 0 for value in values):
        raise Refused("stall intervals must be positive whole minutes")
    return tuple(value * 60 for value in values)


def terminal_signal(cfg,state,owner,receipt,run=subprocess.run):
    view = owned_session(cfg,state,owner,receipt,run)
    action = state["actions"][receipt]
    signal = dict(herdr=view["herdr"],terminal=view["terminal"],delivery=action["status"])
    if view["herdr"] == "live":
        data = run(["hc","read","--lines","0",view["terminal"]],capture_output=True,timeout=15,check=True).stdout
        if owned_session(cfg,state,owner,receipt,run) != view:
            raise Refused("worker changed during stall observation")
        signal["screenSha256"] = hashlib.sha256(data).hexdigest()
    return signal


# What the last observation of each project's epoch found unchanged, kept here so an idle minute writes nothing: the
# journal holds the observations that differ; the clock of an unchanged one (when it ran, when it is next due) is memory.
_UNCHANGED={}


def tick(cfg,store,epoch,now,interval,threshold,*,watchdog_slot=None,observe=terminal_signal):
    """Observe without sending input. Watchdog repairs a missed deadline once per slot."""
    for _ in turns(store, 8):
        tip,state = store.read()
        check_epoch(state,epoch)
        owner = state.get("owner") or {}
        if state["project"] != cfg["project"] or owner.get("machine") != cfg["machine"]:
            raise Refused("stall check requires the owning project and machine")
        jobs = state.setdefault("jobs",{})
        if watchdog_slot is not None and watchdog_slot in jobs:
            return jobs[watchdog_slot]
        watch = state.get("stallWatch")
        if not watch or watch["epoch"] != epoch:
            watch = state["stallWatch"] = dict(epoch=epoch, startedAt=now, dueAt=next_minute(now),
                                               lastRun=None, workers={}, stalls=[])
            outcome = "started"
        elif watchdog_slot:
            quiet = _UNCHANGED.get((cfg["project"],epoch,watch["startedAt"]),{})
            last = quiet.get("lastRun") or (watch["lastRun"] if watch["lastRun"] is not None else watch["startedAt"])
            if now-last > 2*interval and quiet.get("dueAt",watch["dueAt"]) <= now:
                watch["dueAt"] = next_minute(now)
                outcome = "restored"
            else:
                outcome = "scheduled"
        elif now < _UNCHANGED.get((cfg["project"],epoch,watch["startedAt"]),{}).get("dueAt",watch["dueAt"]):
            return watch
        else:
            workers, stalls = {}, []
            for receipt,action in state["actions"].items():
                if action["epoch"] != epoch or action["status"] == "settled":
                    continue
                holds = [hold for hold in action.get("rateHolds",{}).values() if "releasedAt" not in hold]
                if holds:
                    workers[receipt] = dict(signal=None,since=min(h["observedAt"] for h in holds),
                                            status="rate-limited",wakeAt=max(h["wakeAt"] for h in holds))
                    continue
                try:
                    signal = observe(cfg,state,owner,receipt)
                except Exception as error:
                    # One worker whose terminal cannot be read is unverified this minute; the rest are observed. The
                    # same failure for five minutes is said once as a process defect (it stays unverified).
                    from .read_faults import hold,holder
                    hold(holder(cfg.get("project")),"Stall check",error,issue=action["issue"])
                    workers[receipt] = dict(signal=None,since=None,status="unverified")
                    continue
                from .read_faults import clear,holder
                clear(holder(cfg.get("project")),"Stall check",action["issue"])
                prior = watch["workers"].get(receipt,{})
                since = prior["since"] if prior.get("signal") == signal else now
                status = "stalled" if now-since >= threshold else "observed"
                workers[receipt] = dict(signal=signal,since=since,status=status)
                if status == "stalled":
                    stalls.append(dict(issue=action["issue"],stage=action["stage"],receipt=receipt,since=since))
            due=((now+interval+59)//60)*60
            if workers == watch["workers"] and stalls == watch["stalls"]:
                _UNCHANGED[(cfg["project"],epoch,watch["startedAt"])]=dict(lastRun=now,dueAt=due)
                return watch
            _UNCHANGED.pop((cfg["project"],epoch,watch["startedAt"]),None)
            # The interval begins after this observation, rounded up to a scheduler minute.
            watch.update(workers=workers,stalls=stalls,lastRun=now,dueAt=((now+interval+59)//60)*60)
            outcome = "observed"
        if watchdog_slot:
            if not watchdog_slot.startswith(cfg["project"]+"/stall-watchdog/"):
                raise Refused("stall watchdog slot belongs to another project")
            record = jobs[watchdog_slot] = dict(job="stall-watchdog",slot=watchdog_slot,state="complete",
                    epoch=epoch,result=outcome,nextCheck=watch["dueAt"],receipt=watchdog_slot)
        else:
            record = watch
        try:
            store.append(tip,state)
            return record
        except Conflict:
            continue
    raise Conflict("stall observations changed before the journal write")
