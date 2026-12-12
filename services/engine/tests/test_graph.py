import copy

from nodeweave.core.graph import compile_plan, validate
from nodeweave.core.scheduler import advance, default_taken_ports, final_status, initial_state, is_complete

# The example workflow from the PRD (Part 3), plus a join node after the If.
PRD_EXAMPLE = {
    "schemaVersion": 1,
    "nodes": [
        {"id": "trigger", "type": "trigger.webhook", "config": {}},
        {"id": "fetch", "type": "http.request", "config": {"method": "GET", "url": "{{trigger.body.url}}"}},
        {"id": "summarize", "type": "llm.chat",
         "config": {"provider": "mock", "model": "mock-1", "prompt": "Summarize: {{nodes.fetch.output.body}}"}},
        {"id": "isUrgent", "type": "logic.if", "config": {"expr": "nodes.summarize.output.text contains 'urgent'"}},
        {"id": "urgent", "type": "transform", "config": {"output": {"level": "high"}}},
        {"id": "normal", "type": "transform", "config": {"output": {"level": "low"}}},
        {"id": "done", "type": "transform", "config": {"output": {"ok": True}}},
    ],
    "edges": [
        {"from": "trigger", "to": "fetch"},
        {"from": "fetch", "to": "summarize"},
        {"from": "summarize", "to": "isUrgent"},
        {"from": "isUrgent", "fromPort": "true", "to": "urgent"},
        {"from": "isUrgent", "fromPort": "false", "to": "normal"},
        {"from": "urgent", "to": "done"},
        {"from": "normal", "to": "done"},
    ],
}


def codes(defn):
    return {e["code"] for e in validate(defn)}


def test_valid_example():
    assert validate(PRD_EXAMPLE) == []


def test_cycle_detected():
    d = copy.deepcopy(PRD_EXAMPLE)
    d["edges"].append({"from": "done", "to": "fetch"})
    assert "CYCLE" in codes(d)


def test_dangling_edge_and_bad_port():
    d = copy.deepcopy(PRD_EXAMPLE)
    d["edges"].append({"from": "fetch", "to": "ghost"})
    d["edges"].append({"from": "fetch", "fromPort": "maybe", "to": "done"})
    assert {"DANGLING_EDGE", "BAD_PORT"} <= codes(d)


def test_missing_config_and_downstream_reference():
    d = copy.deepcopy(PRD_EXAMPLE)
    d["nodes"][1]["config"]["url"] = ""
    d["nodes"][4]["config"]["output"] = "{{nodes.done.output}}"  # 'done' is downstream of 'urgent'
    c = codes(d)
    assert "MISSING_CONFIG" in c and "BAD_REFERENCE" in c


def test_unreachable():
    d = copy.deepcopy(PRD_EXAMPLE)
    d["nodes"].append({"id": "orphan", "type": "transform", "config": {"output": 1}})
    assert "UNREACHABLE" in codes(d)


def _run(plan, if_result):
    state = initial_state(plan)
    ready, order = list(plan["roots"]), []
    while ready:
        nid = ready.pop(0)
        order.append(nid)
        out = {"result": if_result} if plan["nodes"][nid]["type"] == "logic.if" else {}
        nxt, _ = advance(plan, state, nid, "succeeded", default_taken_ports(plan, nid, "succeeded", out))
        ready.extend(nxt)
    return state, order


def test_branch_pruning_and_join_still_fires():
    plan = compile_plan(PRD_EXAMPLE)
    state, order = _run(plan, if_result=True)
    assert "urgent" in order and "normal" not in order
    assert state["finished"]["normal"] == "skipped"
    assert order[-1] == "done"  # the join ran even though one parent was skipped
    assert is_complete(plan, state) and final_status(state) == "succeeded"


def test_redelivered_completion_is_noop():
    plan = compile_plan(PRD_EXAMPLE)
    state = initial_state(plan)
    first = advance(plan, state, "trigger", "succeeded", {"out"})
    second = advance(plan, state, "trigger", "succeeded", {"out"})
    assert first == (["fetch"], []) and second == ([], [])


def test_parallel_fan_out():
    d = {
        "schemaVersion": 1,
        "nodes": [{"id": "t", "type": "trigger.manual", "config": {}}]
        + [{"id": f"b{i}", "type": "transform", "config": {"output": i}} for i in range(3)],
        "edges": [{"from": "t", "to": f"b{i}"} for i in range(3)],
    }
    plan = compile_plan(d)
    nxt, _ = advance(plan, initial_state(plan), "t", "succeeded", {"out"})
    assert sorted(nxt) == ["b0", "b1", "b2"]
