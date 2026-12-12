"""Set each listed issue to Planned on org project 2 (DiscipledChurch, "Multipli"). Run through plan-status.sh.

Every listed issue's Status is read first; nothing is set until all have been read. An issue that is In Progress,
Ready, Not Ready, Complete, Needs Review or Done is skipped and named ("Skipped #N: <Status>."), because anything being
worked on stays In Progress (ruling Q2) and a reviewed or finished issue keeps its Status (ruling N2); a skip doesn't
change the exit code. Every other issue, in the order given, is set to Planned through set-status.sh; then each one's
Status is read back ("Read back #N: Planned").

Exit codes: 0 set and read back (or skipped); 1 bad arguments; 3 a gh call failed or returned unexpected output,
set-status.sh failed (no later issue is set), or a read-back differs. Nothing is refused, so 2 is unused.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import set_status  # noqa: E402  (reported, the exit-3 failure line; python3 -I leaves this folder off sys.path)
import start_task  # noqa: E402  (status, the project Status read, and set_all, the set-status.sh calls and read-backs)

USAGE = "usage: plan-status.sh <issue-number>..."
STATUS = "Planned"
SKIPPED = ("In Progress", "Ready", "Not Ready", "Complete", "Needs Review", "Done")


def plan_status(numbers):
    targets, skipped = [], []
    for number in numbers:
        current = start_task.status(number)
        if current in SKIPPED:
            skipped.append((number, current))
        else:
            targets.append(number)
    for number, current in skipped:
        print("Skipped #%d: %s." % (number, current))
    start_task.set_all(targets, STATUS)
    return 0


def main(args):
    if not args or not all(re.fullmatch(r"[1-9][0-9]*", arg) for arg in args):
        print(USAGE, file=sys.stderr)
        return 1
    return set_status.reported("plan-status", lambda: plan_status([int(arg) for arg in args]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
