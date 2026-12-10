"""Deterministic delivery gates; the tracker and Git host supply observed facts."""

from dataclasses import dataclass
import re

SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


@dataclass(frozen=True)
class PullRequest:
    number: int
    issue: int
    head: str
    created: str
    base: str
    draft: bool
    open: bool
    status: str
    reviewed_head: str
    exemption_verified: bool


def ready_queue(prs, default_branch):
    """Select potential additions. Reverify head after all network reads, before applying a merge."""
    return sorted(
        (
            pr
            for pr in prs
            if pr.status == "Ready"
            and pr.open
            and not pr.draft
            and pr.base == default_branch
            and SHA.fullmatch(pr.head)
            and pr.head == pr.reviewed_head
            and pr.exemption_verified
        ),
        key=lambda pr: (pr.created, pr.number),
    )


def completion_gate(*, threads, conflicts, metadata_valid, checks, delivery_verified):
    if threads or conflicts or not metadata_valid or not delivery_verified:
        return "refused"
    if any(result == "failed" for result in checks):
        return "refused"
    if not checks or any(result != "passed" for result in checks):
        return "pending"
    return "accepted"


def verified_merge(*, recorded_head, host_head, ancestor, host_merged, prior_status):
    return bool(
        prior_status == "Ready"
        and SHA.fullmatch(recorded_head)
        and recorded_head == host_head
        and ancestor is True
        and host_merged is True
    )
