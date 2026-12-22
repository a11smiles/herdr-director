"""One line about a pass of a lane that took long or left something unserved: what each Task took and how it ended, which
Tasks the pass did not reach, how long it waited for the write lock, and what it lost. It only reports: it changes
nothing that is served, in what order, or recorded."""
import functools
import math
import sys

# A pass longer than this many seconds is said, however it ended.
SLOW=10
# The same content (same Tasks, same outcomes) is said again no sooner than this many seconds.
REPEAT=300


def safe(method):
    """Reporting never alters a pass: a failure inside it is swallowed and changes nothing."""
    @functools.wraps(method)
    def guarded(self,*args,**kwargs):
        try:
            return method(self,*args,**kwargs)
        except Exception:
            return None
    return guarded


class PassReport:
    def __init__(self,name,clock,memory=None):
        self.name,self.clock=name,clock
        # What the last line said and when, kept by the lane across passes.
        self.memory=memory if memory is not None else {}
        self.retries,self.lost_tries=0,0
        self.began=clock()
        self.rows,self.unreached,self.waited,self.moved=[],[],0.0,0
        self.current=None

    @safe
    def serving(self,key,task,in_lane):
        """A Task of this lane is about to be served: `in_lane` decides it, and a failure there means it is not reported."""
        self.current=None
        if in_lane(task):
            self.current=dict(key=key,stage=task.get("stage"),began=self.clock(),waited=0.0,outcome=None,wrote=False)

    @safe
    def asking(self):
        self.asked=self.clock()

    @safe
    def locked(self):
        """This Task has the pull request write lock: the seconds it waited for it."""
        seconds=self.clock()-self.asked
        self.waited+=seconds
        if self.current:
            self.current["waited"]+=seconds

    @safe
    def wrote(self):
        if self.current:
            self.current["wrote"]=True

    @safe
    def retried(self):
        self.retries+=1

    @safe
    def lost_append(self,tries):
        self.lost_tries=tries

    @safe
    def failed(self,error,describe):
        """The Task in hand ended with this error; `describe` names its outcome."""
        self.ended(describe(error))

    @safe
    def record_moved(self):
        if self.current and self.current["outcome"]!="record-moved":
            self.moved+=1
            self.current["outcome"]="record-moved"

    @safe
    def ended(self,outcome=None):
        """The Task in hand is finished; its outcome is the one named, else what was noted, else whether it wrote."""
        row=self.current
        if row is None:
            return
        self.current=None
        row["seconds"]=max(0.0,self.clock()-row["began"]-row["waited"])
        row["outcome"]=outcome or row["outcome"] or ("advanced" if row["wrote"] else "unchanged")
        self.rows.append(row)

    @safe
    def not_reached(self,rows,why):
        self.unreached.extend((key,stage,why) for key,stage in rows)

    def line(self):
        """The one line to say, or None for a quick pass that served everything."""
        total=self.clock()-self.began
        plain=("advanced","unchanged")
        if total<=SLOW and not self.unreached and not self.moved and not self.lost_tries:
            return None
        parts,quiet=[],0
        for row in self.rows:
            if row["outcome"] in plain and round(row["seconds"])<1:
                quiet+=1
                continue
            parts.append(f"#{row['key']} {row['stage']} {round(row['seconds'])} s {row['outcome']}"
                         +(" (retried next pass)" if row["outcome"]=="record-moved" else ""))
        if quiet:
            parts.append(f"{quiet} more served in under 1 s")
        parts.extend(f"#{key} not reached ({why})" for key,stage,why in self.unreached)
        if round(self.waited)>=1:
            parts.append(f"waited {round(self.waited)} s for the pull request write lock (held by another lane)")
        if self.lost_tries:
            parts.append(f"journal append lost after {self.lost_tries} tries")
        elif self.retries:
            parts.append(f"{self.retries} journal append retries")
        return f"{self.name} pass took {round(total)} s: "+"; ".join(parts)

    @safe
    def say(self):
        text=self.line()
        if not text:
            return
        now=self.clock()
        sign=([(row["key"],row["stage"],row["outcome"],round(math.log2(row["seconds"]+1))) for row in self.rows],self.unreached,
              self.moved>0,self.lost_tries,self.retries,round(self.waited)>=1)
        if self.memory.get("sign")==sign and now-self.memory["at"]<REPEAT:
            return
        self.memory.update(sign=sign,at=now)
        print(text,file=sys.stderr,flush=True)
