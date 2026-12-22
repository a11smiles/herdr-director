"""When an hourly train build may still change the train of the next promotion slot.

A promotion prepares the train of its slot: it screens, rebuilds, measures and merges it. A build that publishes to that
train while the promotion is at work changes the head under it, and the promotion starts over. A build that cannot
finish its check, publication and review before the slot is therefore left for the train after it."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# How long before a promotion slot a build is too late to change that slot's train: its check, publication and review.
BUILD_LEAD = timedelta(minutes=30)
# The steps of a build that come before it writes to the train.
UNPUBLISHED = {"screen-train", "assemble-train", "report-member-failures", "verify-build", "identify-build-failure",
               "reconcile-existing-build-failure", "publish-train"}


def on_a_slot(instant):
    """True when the instant is a whole minute: a promotion slot is a scheduled time or the minute of a promotion run
    ahead of its schedule, and a train is named to the minute for it."""
    return instant.second == 0 and instant.microsecond == 0


def next_promotion(binding, instant):
    """The first promotion slot at or after the instant, as its job slot name and its UTC time, or None."""
    config = (binding.get("project") or {}).get("train") or {}
    try:
        zone, times = ZoneInfo(config["timeZone"]), config["promotions"]
        local = instant.astimezone(zone)
        found = []
        for day in range(-1, 3):
            date = (local + timedelta(days=day)).date()
            for text in times:
                hour, minute = text.split(":")
                found.append(datetime(date.year, date.month, date.day, int(hour), int(minute), tzinfo=zone)
                             .astimezone(timezone.utc))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    after = sorted(when for when in found if when >= instant.replace(second=0, microsecond=0))
    if not after:
        return None
    return f"{binding['slug']}/train-promotion/{after[0].isoformat()}", after[0]


def build_deferral(binding, state, slot):
    """Why the build of this slot must not change the next promotion's train, or None. Either the promotion slot is
    within BUILD_LEAD of the build, or its promotion job is already reserved."""
    try:
        instant = datetime.fromisoformat(slot.rsplit("/", 1)[-1])
    except ValueError:
        return None
    if instant.tzinfo is None:
        return None
    coming = next_promotion(binding, instant)
    if not coming:
        return None
    name, when = coming
    at = when.strftime("%H:%M UTC")
    held = (state.get("jobs") or {}).get(name)
    if held is not None and (held or {}).get("state") != "complete":
        return f"the {at} promotion has reserved its slot"
    if held is not None:
        # The promotion of the slot this build feeds has ended (a promotion run ahead of its slot is keyed by the minute
        # it ran, so this is the slot's own): a train made now would be named for a time that has passed.
        return f"the {at} promotion has already run"
    if when - instant < BUILD_LEAD:
        return f"it cannot be checked, published and reviewed before the {at} promotion"
    return None
