"""Publish-time validation and compilation of a WorkflowDefinition (FR-6, engine step 1)."""
from __future__ import annotations

import json
import os
from collections import deque
from pathlib import Path
from typing import Any

from .expressions import ExpressionError, expression_refs, parse, template_refs

# Single source of truth lives in packages/shared-schema (PRD risk: schema drift).
# In Docker the file is copied to /app/shared-schema and NODE_TYPES_PATH points at it.
_REPO_PATH = Path(__file__).resolve().parents[4] / "packages" / "shared-schema" / "schemas" / "node-types.json"


def load_node_types() -> dict[str, Any]:
    path = Path(os.environ.get("NODE_TYPES_PATH", _REPO_PATH))
    return json.loads(path.read_text())


NODE_TYPES = load_node_types()


def _err(code: str, message: str, node_id: str | None = None) -> dict:
    e = {"code": code, "message": message}
    if node_id:
        e["nodeId"] = node_id
    return e


def validate(defn: dict, node_types: dict | None = None) -> list[dict]:
    """Return a list of errors; empty list means publishable."""
    types = node_types or NODE_TYPES
    errors: list[dict] = []

    if defn.get("schemaVersion") != 1:
        return [_err("SCHEMA_VERSION", "schemaVersion must be 1")]
    nodes = defn.get("nodes") or []
    edges = defn.get("edges") or []

    by_id: dict[str, dict] = {}
    for n in nodes:
        nid = n.get("id")
        if not nid:
            errors.append(_err("NODE_ID", "every node needs an id"))
            continue
        if nid in by_id:
            errors.append(_err("DUPLICATE_ID", f"duplicate node id {nid}", nid))
        by_id[nid] = n
        if n.get("type") not in types:
            errors.append(_err("UNKNOWN_TYPE", f"unknown node type {n.get('type')}", nid))
    if errors:
        return errors

    # edges: dangling + port names
    parents: dict[str, set[str]] = {nid: set() for nid in by_id}
    children: dict[str, set[str]] = {nid: set() for nid in by_id}
    for e in edges:
        src, dst = e.get("from"), e.get("to")
        if src not in by_id or dst not in by_id:
            errors.append(_err("DANGLING_EDGE", f"edge {src} -> {dst} points at a missing node"))
            continue
        out_port = e.get("fromPort", "out")
        in_port = e.get("toPort", "in")
        if out_port not in types[by_id[src]["type"]]["outputs"]:
            errors.append(_err("BAD_PORT", f"{src} has no output port '{out_port}'", src))
        if in_port not in types[by_id[dst]["type"]]["inputs"]:
            errors.append(_err("BAD_PORT", f"{dst} has no input port '{in_port}'", dst))
        parents[dst].add(src)
        children[src].add(dst)

    # exactly one trigger, and it is the only root
    triggers = [nid for nid, n in by_id.items() if n["type"].startswith("trigger.")]
    if len(triggers) != 1:
        errors.append(_err("TRIGGER_COUNT", f"need exactly one trigger node, found {len(triggers)}"))

    # cycles: Kahn's algorithm
    indeg = {nid: len(p) for nid, p in parents.items()}
    q = deque([nid for nid, d in indeg.items() if d == 0])
    order = []
    while q:
        nid = q.popleft()
        order.append(nid)
        for c in children[nid]:
            indeg[c] -= 1
            if indeg[c] == 0:
                q.append(c)
    if len(order) != len(by_id):
        stuck = sorted(set(by_id) - set(order))
        errors.append(_err("CYCLE", f"cycle involving: {', '.join(stuck)}"))
        return errors  # ancestry below assumes a DAG

    # reachability from the trigger
    if len(triggers) == 1:
        seen, stack = set(), [triggers[0]]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(children[cur])
        for nid in by_id:
            if nid not in seen:
                errors.append(_err("UNREACHABLE", f"{nid} is not connected to the trigger", nid))

    # ancestors (for "template must reference an upstream node")
    ancestors: dict[str, set[str]] = {}
    for nid in order:
        a = set()
        for p in parents[nid]:
            a |= {p} | ancestors[p]
        ancestors[nid] = a

    for nid, n in by_id.items():
        spec = types[n["type"]]["config"]
        cfg = n.get("config") or {}
        for key in spec.get("required", []):
            if cfg.get(key) in (None, ""):
                errors.append(_err("MISSING_CONFIG", f"{nid}: '{key}' is required", nid))
        refs = template_refs(cfg)
        if n["type"] == "logic.if" and cfg.get("expr"):
            try:
                parse(cfg["expr"])
                refs |= expression_refs(cfg["expr"])
            except ExpressionError as ex:
                errors.append(_err("BAD_EXPRESSION", f"{nid}: {ex}", nid))
        for r in refs:
            if r not in by_id:
                errors.append(_err("BAD_REFERENCE", f"{nid} references unknown node '{r}'", nid))
            elif r not in ancestors[nid]:
                errors.append(_err("BAD_REFERENCE", f"{nid} references '{r}', which is not upstream", nid))
    return errors


def compile_plan(defn: dict) -> dict:
    """Assumes validate() returned no errors. Output is stored as workflow_versions.compiled."""
    nodes = {
        n["id"]: {
            "type": n["type"],
            "config": n.get("config") or {},
            "retry": n.get("retry") or {"max": 0},
            "timeoutMs": n.get("timeoutMs", 30000),
            "onError": n.get("onError", "fail"),
        }
        for n in defn["nodes"]
    }
    children: dict[str, list[dict]] = {nid: [] for nid in nodes}
    indegree = {nid: 0 for nid in nodes}
    for e in defn["edges"]:
        children[e["from"]].append({"to": e["to"], "fromPort": e.get("fromPort", "out")})
        indegree[e["to"]] += 1
    roots = [nid for nid, d in indegree.items() if d == 0]
    return {
        "nodes": nodes,
        "children": children,
        "indegree": indegree,
        "roots": roots,
        "settings": defn.get("settings") or {},
    }
