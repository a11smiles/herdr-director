"""One line about a pass of a lane that took long or left something unserved: what each Task took and how it ended, which
Tasks the pass did not reach, how long it waited for the write lock, and what it lost. It only reports: it changes
nothing that is served, in what order, or recorded."""
import sys

# A pass longer than this many seconds is said, however it ended.
SLOW=10


class PassReport:
    def __init__(self,name,clock):
        self.name,self.clock=name,clock
        self.began=clock()
        self.rows,self.unreached,self.waited,self.moved,self.lost=[],[],0.0,0,0
        self.current=None

    def serving(self,key,stage):
        self.current=dict(key=key,stage=stage,began=self.clock(),waited=0.0,outcome=None,wrote=False)

    def locked(self,seconds):
        """Seconds this Task waited for the pull request write lock."""
        self.waited+=seconds
        if self.current:
            self.current["waited"]+=seconds

    def wrote(self):
        if self.current:
            self.current["wrote"]=True

    def lost_append(self):
        self.lost+=1

    def record_moved(self):
        if self.current and self.current["outcome"]!="record-moved":
            self.moved+=1
            self.current["outcome"]="record-moved"

    def ended(self,outcome=None):
        """The Task in hand is finished; its outcome is the one named, else what was noted, else whether it wrote."""
        row=self.current
        if row is None:
            return
        self.current=None
        row["seconds"]=max(0.0,self.clock()-row["began"]-row["waited"])
        row["outcome"]=outcome or row["outcome"] or ("advanced" if row["wrote"] else "unchanged")
        self.rows.append(row)

    def not_reached(self,rows,why):
        self.unreached.extend((key,stage,why) for key,stage in rows)

    def line(self):
        """The one line to say, or None for a quick pass that served everything."""
        total=self.clock()-self.began
        plain=("advanced","unchanged")
        if total<=SLOW and not self.unreached and not self.moved and not self.lost:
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
        if self.lost:
            parts.append(f"{self.lost} lost journal appends")
        return f"{self.name} pass took {round(total)} s: "+"; ".join(parts)

    def say(self):
        text=self.line()
        if text:
            print(text,file=sys.stderr,flush=True)
