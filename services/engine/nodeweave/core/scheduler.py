"""Pure DAG-advance logic (engine steps 4 and 6). No I/O, so it is easy to test.

The worker loads runs.state under a row lock, calls these functions, saves state,
then enqueues whatever `advance` returns.

state = {
  "remaining": {node_id: parents_not_yet_finished},
  "activated": [node_ids that received at least one *taken* edge],
  "finished":  {node_id: "succeeded" | "failed" | "skipped"},
}
Join rule for v1: a node runs when all parents have finished and at least one
incoming edge was taken (an "any" join). Untaken branches are skipped and the
skip propagates, so joins downstream of an If still fire.
"""
from __future__ import annotations


def initial_state(plan: dict) -> dict:
    return {"remaining": dict(plan["indegree"]), "activated": list(plan["roots"]), "finished": {}}


def default_taken_ports(plan: dict, node_id: str, status: str, output) -> set[str]:
    node = plan["nodes"][node_id]
    if status == "failed":
        return {"error"} if node["onError"] == "errorPort" else (
            {"out"} if node["onError"] == "continue" else set())
    if node["type"] == "logic.if":
        return {"true"} if output and output.get("result") else {"false"}
    return {"out"}


def advance(plan: dict, state: dict, node_id: str, status: str, taken_ports: set[str]) -> tuple[list[str], list[str]]:
    """Record node_id as finished. Returns (nodes_to_enqueue, nodes_marked_skipped)."""
    if node_id in state["finished"]:
        return [], []  # idempotent: redelivered completion
    activated = set(state["activated"])
    to_run, skipped = [], []
    stack = [(node_id, status, taken_ports)]
    while stack:
        nid, st, ports = stack.pop()
        state["finished"][nid] = st
        for edge in plan["children"][nid]:
            child = edge["to"]
            state["remaining"][child] -= 1
            if edge["fromPort"] in ports:
                activated.add(child)
            if state["remaining"][child] == 0:
                if child in activated:
                    to_run.append(child)
                else:
                    skipped.append(child)
                    stack.append((child, "skipped", set()))
    state["activated"] = sorted(activated)
    return to_run, skipped


def is_complete(plan: dict, state: dict) -> bool:
    return len(state["finished"]) == len(plan["nodes"])


def final_status(state: dict) -> str:
    statuses = set(state["finished"].values())
    if "failed" in statuses:
        return "partial"  # a node failed but its onError let the run continue
    return "succeeded"
