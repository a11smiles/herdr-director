"""Exhaustively explore a two-stage finite projection of reservation and settlement."""

import argparse
from collections import deque
import json
from kit.runtime.dispatch import STAGES, new_state, reserve, acknowledge, record_launch, settle, Refused
import copy


def projected(state):
    return tuple(
        tuple(
            (state["actions"][a]["status"], state["actions"][a].get("disposition"))
            for a in state["stages"].get("1/" + stage, [])
        )
        for stage in ("plan", "conformance")
    )


def explore(limit=5):
    initial = new_state("fixture")
    initial["epoch"] = 1
    seen = {projected(initial)}
    pending = deque([initial])
    edges = 0
    while pending:
        state = pending.popleft()
        for stage in ("plan", "conformance"):
            history = state["stages"].get("1/" + stage, [])
            last = state["actions"][history[-1]] if history else None
            for kind in ("reserve", "ack", "approve", "revise"):
                successor = copy.deepcopy(state)
                try:
                    if kind == "reserve":
                        reserve(successor, 1, stage, str(len(history)), 1)
                    elif last is None:
                        continue
                    elif kind == "ack":
                        acknowledge(successor, last["id"], 1, "terminal")
                    else:
                        settle(
                            successor,
                            last["id"],
                            1,
                            "approved" if kind == "approve" else "revision-required",
                        )
                except Refused:
                    continue
                key = projected(successor)
                if any(len(h) > limit for h in key):
                    raise ValueError("stage ceiling exceeded: " + str(key))
                if key == projected(state):
                    continue
                edges += 1
                if key not in seen:
                    seen.add(key)
                    pending.append(successor)
    per_stage = exercise_all_stages(limit)
    return {
        "states": len(seen),
        "edges": edges,
        "stages": ["plan", "conformance"],
        "limit": limit,
        "independent_stage_totals": per_stage,
        "project_stage_totals": exercise_coaching_window(),
    }


def exercise_coaching_window():
    from kit.runtime.coaching import admit_coach
    state = new_state("project")
    state["epoch"] = 1
    slot = "project/coaching/window"
    state["jobs"] = {slot:dict(job="coaching",state="reserved",evidence="packet")}
    for _ in range(6):
        admit_coach(state,None,"coaching",slot,1,slot=slot,evidence="packet",head="a"*40,capacity=None)
    if len(state["actions"]) != 1:
        raise ValueError("one coaching window admitted multiple actors")
    return {"coaching":len(state["actions"])}


def exercise_all_stages(limit):
    state = new_state("all-stages")
    state["epoch"] = 1
    totals = {}
    for ordinal in range(1, limit + 1):
        for stage in sorted(STAGES):
            scope=dict(verified_delivery_head=True,iteration_key="e"*64) if stage=="iteration-conflict-review" else {}
            action = reserve(state, 1, stage, str(ordinal), 1,**scope)
            if action["ordinal"] != ordinal:
                raise ValueError("stage inherited another stage's turn")
            record_launch(state, action["id"], 1, "t1")
            acknowledge(state, action["id"], 1, "t1")
            settle(state, action["id"], 1, "revision-required")
            totals[stage] = ordinal
    for stage in sorted(STAGES):
        try:
            scope=dict(verified_delivery_head=True,iteration_key="e"*64) if stage=="iteration-conflict-review" else {}
            reserve(state, 1, stage, "extra", 1,**scope)
        except Refused:
            continue
        raise ValueError("stage ceiling exceeded: " + stage)
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    try:
        print(json.dumps(explore(args.limit)))
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
