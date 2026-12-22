"""The reads a candidate needs are made before the pass reaches it, a few candidates ahead, so the pass does not stand still for them.

One candidate costs the pass its Task read, its readiness check and its sizing, each a read of GitHub of about a second, one after
the other; a pass over eighteen candidates spent most of a minute there. The next few candidates of the pass are read on threads of
their own while the pass considers the one before them. Nothing is decided by what is read ahead and nothing is written: the Task is
read as `observe` reads it (taken by the pass's first read of that Task, which the pass still confirms with its second), and the
readiness check is measured with no default lane written (its answers wait in the pass's reads, pass_reads, for the pass to ask).
A read that fails ahead is read again by the pass itself, which meets the failure on its own. The first candidate alone is read at
once; the ones beyond it are read only after the pass found the one before them not startable, WINDOW beyond it, and
WINDOW more for each further candidate found not startable, up to MOST: a pass that seats its first candidate has read nothing
it did not use, and a pass in which nothing starts has its reads in parallel as soon as that is certain. `close` ends the reads not yet started. The threads are daemons."""
import threading

WINDOW=6   # candidates read beyond the one the pass has found not startable, and how many more for each further one
MOST=12    # the most candidates read beyond the one the pass is at: the waits of one Requirement's review overlap the next reads
WAIT=30   # most seconds the pass waits for a read that is under way before it reads for itself (less when its budget is nearly spent)


class Ahead:
    def __init__(self,ctx,rows,*,observe,readiness=None,window=WINDOW,most=MOST,remaining=None):
        from .pass_reads import carry
        self.rows,self.observe,self.readiness,self.window,self.most=list(rows),observe,readiness,window,max(window,most)
        self.found=0                # candidates the pass found not startable
        self.remaining=remaining    # seconds of the pass's budget left, or None
        self.ctx,self.carry=ctx,carry
        self.cells,self.next,self.lock,self.closed={},0,threading.Lock(),False
        self.ahead(1-window)        # the first candidate only: the pass is certain to use it

    def ahead(self,reached):
        """Start the reads of the candidates up to the window beyond the one reached."""
        with self.lock:
            stop=min(len(self.rows),reached+(self.window if reached<=0 else min(self.most,self.window*self.found)))
            while self.next<stop and not self.closed:
                row=self.rows[self.next]
                self.next+=1
                cell=self.cells[row["issue"]]=dict(done=threading.Event(),task=None)
                threading.Thread(target=self.carry(self.read),args=(row,cell),daemon=True,name="read-ahead").start()

    def close(self):
        """The pass is over: no read that has not started starts."""
        with self.lock:
            self.closed=True

    def read(self,row,cell):
        """The Task and its readiness are read at the same time: neither needs the other's answer."""
        try:
            if self.closed:
                return
            def task():
                cell.update(task=self.observe(self.ctx.binding,row))
            def ready():
                self.readiness and self.readiness(self.ctx.binding["root"],row["issue"])
            def attempt(read):
                try:
                    if not self.closed:
                        read()
                except Exception:
                    pass        # the pass reads it again itself and meets the failure on its own
            second=threading.Thread(target=self.carry(attempt),args=(ready,),daemon=True,name="read-ahead")
            second.start()
            attempt(task)
            second.join()
        finally:
            cell["done"].set()

    def reached(self,issue):
        """The pass found this candidate not startable: the reads beyond it start."""
        for index,row in enumerate(self.rows):
            if row["issue"]==issue:
                with self.lock:
                    self.found+=1
                self.ahead(index+1)
                return

    def first(self,row,observe):
        """The Task's first read, from the read made ahead when it succeeded; `observe` itself otherwise or for any later read."""
        cell=self.cells.pop(row["issue"],None)
        left=WAIT if self.remaining is None else max(0,min(WAIT,self.remaining()))
        if cell and cell["done"].wait(left) and cell["task"] is not None:
            return cell["task"]
        return observe(self.ctx.binding,row)
