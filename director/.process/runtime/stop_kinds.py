"""The kinds of stop the process can write, and which of them are a fault of the process itself.

The owner is asked only for a product decision or for something only he can fix. A stop that the process classes as its own
defect (it named a step and refused that same step, its project start or publication was never made, no ruling could be
made, it refused a handoff it should have taken) is the kit's to repair: no Governor turn is spent on it, because the
Governor cannot repair the kit, and no Alert or owner park is ever made of it, whatever turns the Governor has left. It is
held for process repair and looked at again whenever the kit release or the Task's state changes (stop_rulings.reexamine).

Every stop kind is registered here with a sample of its words, so that one test walks the whole registry. A stop the
registry does not know is not a fault; a new kind that is must be added here."""
import re

# (name, pattern over the stop's words, is a fault of the process, a sample of its words)
KINDS=(
    ("named-dispatch-refused",r"the process named dispatching [a-z-]+ as the lead's step and refused that dispatch",True,
     "the process named dispatching qa as the lead's step and refused that dispatch (this head and plan already have a review receipt); no step is left to the team, which is a defect in the process"),
    ("project-start-unmade",r"the project's start of the approved plan has not been made",True,
     "the project's start of the approved plan has not been made for 10 minutes (the Task criteria changed); no development turn can be given until it starts and no step is left to the team"),
    ("project-start-refused",r"the project's start of the approved plan has been refused",True,
     "the project's start of the approved plan has been refused for 10 minutes (the Task criteria changed after plan approval); no development turn can be given until it starts and no step is left to the team"),
    ("step-refused",r"(?:publish-task-pr|verify-task-completion|[a-z-]+) has been refused for \d+ minutes for the same reason",True,
     "publish-task-pr has been refused for 30 minutes for the same reason (corrected handoff must retain the original task); the process tries it itself and no step is left to the team"),
    ("step-refused-earlier-release",r"(?:publish-task-pr|verify-task-completion) has been refused for \d+ minutes",True,
     "verify-task-completion has been refused for 30 minutes (it could not be read)"),
    ("no-ruling",r"no ruling could be made on this Task for \d+ minutes",True,
     "no ruling could be made on this Task for 10 minutes (the provider did not answer); the process tries it itself and no step is left to the team"),
    ("handoff-refused",r"the process refused the handoff of the [a-z-]+ worker",True,
     "the process refused the handoff of the development worker 0123456789ab 3 times (it names no head) and neither the worker nor its lead could correct it"),
    ("no-step-for-the-team",r"no step is left to the team",True,
     "the process found a state in which no step is left to the team"),
    ("stage-spent-refused",r"dispatching [a-z-]+ was refused because the stage has no turn left",False,
     "dispatching conformance was refused because the stage has no turn left (stage limit reached); only a ruling gives it one"),
    ("turn-budget",r"turn budget is used up",False,"the development turn budget is used up"),
    ("referred",r"worker referred it without delivering a change",False,"the qa worker referred it without delivering a change"),
    ("no-verdict",r"reviewer session ended without a verdict",False,"the reviewer session ended without a verdict"),
    ("interrupted",r"developer session was interrupted",False,"the developer session was interrupted on its last turn"),
    ("launch",r"worker could not be launched",False,"the qa worker could not be launched on its last turn"),
    ("scope",r"beyond the approved plan scope|beyond its recorded scope",False,
     "the correction of the development worker 0123456789ab needs a.ts beyond the approved plan scope"),
    ("idle-lead",r"left (?:it|the same step) undone",False,
     "its lead was told this step and left it undone for 10 idle minutes"),
    ("delivery-gate",r"delivery gate is held",False,"its delivery gate is held and the process has no route left: checks"),
    ("review-loop",r"did not converge|returned Not Ready on head",False,"development and the qa review did not converge after 3 Governor cases"),
)


def kind(words):
    """The registered kind of a stop's words, or None."""
    text=" ".join(str(words or "").split())
    return next((name for name,pattern,_,_ in KINDS if re.search(pattern,text)),None)


def process_fault(own=None,*,stopped=None,refused=None,defect=None):
    """Whether this stop (a record with its words, or the words themselves) is a fault of the process, which the owner is
    never asked about and the Governor holds no case on. A stop recorded as a defect, or as a refusal of a step the process
    runs itself, is one whatever its words."""
    own=own or {}
    if defect or own.get("defect") or refused or own.get("refused"):
        return True
    words=stopped if stopped is not None else (own.get("stopped") or own.get("reason"))
    name=kind(words)
    return bool(name) and next(fault for each,_,fault,_ in KINDS if each==name)


def asks_owner_of(own):
    """Whether a stop record may be put to the owner in an Alert: it asks, nothing else carries it, and it is no fault of
    the process. The one place that decides it; the Alert sites and the stop writers read it here."""
    return bool(own and own.get("ask") and not own.get("governor") and not own.get("held") and not process_fault(own))
