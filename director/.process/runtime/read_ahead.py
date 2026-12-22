"""The reads a candidate needs are made before the pass reaches it, a few candidates ahead, so the pass does not stand still for them.

One candidate costs the pass its Task read, its readiness check and its sizing, each a read of GitHub of about a second, one after
the other; a pass over eighteen candidates spent most of a minute there. The next few candidates of the pass are read on threads of
their own while the pass considers the one before them. Nothing is decided by what is read ahead and nothing is written: the Task is
read as `observe` reads it (taken by the pass's first read of that Task, which the pass still confirms with its second), and the
readiness check is measured with no default lane written (its answers wait in the pass's reads, pass_reads, for the pass to ask).
A read that fails ahead is read again by the pass itself, which meets the failure on its own. The threads are daemons and at most
WINDOW of them run."""
import threading

WINDOW=6
WAIT=30   # seconds the pass waits for a read that is under way before it reads for itself


class Ahead:
    def __init__(self,ctx,rows,*,observe,readiness=None,window=WINDOW):
        from .pass_reads import carry
        self.rows,self.observe,self.readiness,self.window=list(rows),observe,readiness,window
        self.ctx,self.carry=ctx,carry
        self.cells,self.next,self.lock={},0,threading.Lock()
        self.ahead(0)

    def ahead(self,reached):
        """Start the reads of the candidates up to `window` beyond the one reached."""
        with self.lock:
            stop=min(len(self.rows),reached+self.window)
            while self.next<stop:
                row=self.rows[self.next]
                self.next+=1
                cell=self.cells[row["issue"]]=dict(done=threading.Event(),task=None)
                threading.Thread(target=self.carry(self.read),args=(row,cell),daemon=True,name="read-ahead").start()

    def read(self,row,cell):
        try:
            for read in (lambda:cell.update(task=self.observe(self.ctx.binding,row)),
                         lambda:self.readiness and self.readiness(self.ctx.binding["root"],row["issue"])):
                try:
                    read()
                except Exception:
                    pass        # the pass reads it again itself and meets the failure on its own
        finally:
            cell["done"].set()

    def reached(self,issue):
        """The pass is at this candidate: the reads beyond it start."""
        for index,row in enumerate(self.rows):
            if row["issue"]==issue:
                self.ahead(index+1)
                return

    def first(self,row,observe):
        """The Task's first read, from the read made ahead when it succeeded; `observe` itself otherwise or for any later read."""
        cell=self.cells.pop(row["issue"],None)
        if cell and cell["done"].wait(WAIT) and cell["task"] is not None:
            return cell["task"]
        return observe(self.ctx.binding,row)
