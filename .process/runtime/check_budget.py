"""The time a scheduled check has. The scheduler kills `inventory-due` after 360 seconds and a killed check answers
nothing, so the check keeps its own end, earlier than that. A step that cannot finish by then reports its members as
"not ready this build" and the rest of the answer is still returned."""
import time

SECONDS = 300
PENDING = "not ready this build: %s pending"
_END = None


def start(seconds=SECONDS):
    global _END
    _END = time.monotonic()+seconds


def clear():
    global _END
    _END = None


def remaining():
    """Seconds left, or None when no check is timed."""
    return None if _END is None else _END-time.monotonic()


def expired(least=1):
    left = remaining()
    return left is not None and left < least


def limit(seconds):
    """`seconds`, or less when the check has less left."""
    left = remaining()
    return seconds if left is None else max(1, min(seconds, left))


def end():
    """The monotonic instant the check ends, or None."""
    return _END
