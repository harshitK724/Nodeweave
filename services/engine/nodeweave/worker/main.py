"""arq worker: executes ONE node per job, then advances the DAG (PRD Part 3, engine steps 3–6).

Run with:  arq nodeweave.worker.main.WorkerSettings
"""
from __future__ import annotations

import asyncio
import os
import random
import time
from decimal import Decimal

import structlog
from arq.connections import RedisSettings

from ..core.expressions import ExpressionError, render
from ..core.scheduler import advance, default_taken_ports, final_status, is_complete
from ..db import execute, fetch_all, fetch_one, j, tenant_tx
from ..events import publish
from ..executors import RAW_CONFIG_TYPES, ExecContext, RetryableError, registry

log = structlog.get_logger()
EXECUTORS = registry()
ACTIVE = ("queued", "running")


async def execute_node(ctx, org_id: str, run_id: str, node_id: str, attempt: int):
    redis = ctx["redis"]
    lg = log.bind(tenant_id=org_id, run_id=run_id, node_id=node_id, attempt=attempt)

    # ---- 1. claim the node (idempotent) ------------------------------------------------
    async with tenant_tx(org_id) as conn:
        run = await fetch_one(
            conn,
            """SELECT r.status, r.trigger_payload, v.compiled FROM runs r
               JOIN workflow_versions v ON v.id = r.workflow_version_id WHERE r.id = :id""",
            id=run_id,
        )
        if not run or run["status"] not in ACTIVE:
            return "run-inactive"
        if await fetch_one(
            conn,
            """SELECT 1 FROM node_runs WHERE run_id=:r AND node_id=:n
               AND status IN ('succeeded','failed','skipped','cancelled')""",
            r=run_id, n=node_id,
        ):
            return "already-finished"  # redelivered job -> no-op
        await execute(
            conn,
            """INSERT INTO node_runs (org_id, run_id, node_id, attempt, status, heartbeat_at)
               VALUES (:o, :r, :n, :a, 'running', now())
               ON CONFLICT (run_id, node_id, attempt)
               DO UPDATE SET status='running', started_at=now(), heartbeat_at=now()""",
            o=org_id, r=run_id, n=node_id, a=attempt,
        )
        if run["status"] == "queued":
            await execute(conn, "UPDATE runs SET status='running' WHERE id=:id", id=run_id)
        upstream = await fetch_all(
            conn,
            """SELECT DISTINCT ON (node_id) node_id, output FROM node_runs
               WHERE run_id=:r AND status='succeeded' ORDER BY node_id, attempt DESC""",
            r=run_id,
        )
    await publish(redis, run_id, "node.status", nodeId=node_id, status="running", attempt=attempt)

    plan = run["compiled"]
    node = plan["nodes"][node_id]
    expr_ctx = {"trigger": run["trigger_payload"], "nodes": {u["node_id"]: {"output": u["output"]} for u in upstream}}
    exec_ctx = ExecContext(org_id, run_id, node_id, run["trigger_payload"], expr_ctx)

    # ---- 2. execute with timeout + heartbeat -------------------------------------------
    hb = asyncio.create_task(_heartbeat(org_id, run_id, node_id, attempt))
    t0 = time.perf_counter()
    output, error, status = None, None, "succeeded"
    try:
        cfg = node["config"] if node["type"] in RAW_CONFIG_TYPES else render(node["config"], expr_ctx)
        output = await asyncio.wait_for(EXECUTORS[node["type"]](cfg, exec_ctx), timeout=node["timeoutMs"] / 1000)
    except (RetryableError, asyncio.TimeoutError) as e:
        error = f"{type(e).__name__}: {e}"
        retry = node.get("retry") or {}
        if attempt <= retry.get("max", 0):
            delay = _backoff(retry, attempt)
            async with tenant_tx(org_id) as conn:
                await execute(conn, """UPDATE node_runs SET status='retrying', error=:e, duration_ms=:d
                                       WHERE run_id=:r AND node_id=:n AND attempt=:a""",
                              e=error, d=_ms(t0), r=run_id, n=node_id, a=attempt)
            await redis.enqueue_job("execute_node", org_id, run_id, node_id, attempt + 1,
                                    _job_id=f"{run_id}:{node_id}:{attempt + 1}", _defer_by=delay)
            await publish(redis, run_id, "node.status", nodeId=node_id, status="retrying",
                          attempt=attempt, nextInMs=int(delay * 1000), error=error)
            lg.warning("node.retry", error=error, delay_s=delay)
            return "retrying"
        status = "failed"
    except ExpressionError as e:
        error, status = f"ExpressionError: {e}", "failed"
    except Exception as e:  # permanent failure
        error, status = f"{type(e).__name__}: {e}", "failed"
    finally:
        hb.cancel()

    # ---- 3. record result + advance the DAG in ONE transaction ---------------------------
    to_run, skipped, run_final = [], [], None
    async with tenant_tx(org_id) as conn:
        await execute(
            conn,
            """UPDATE node_runs SET status=:s, output=CAST(CAST(:out AS text) AS jsonb), error=:e, duration_ms=:d
               WHERE run_id=:r AND node_id=:n AND attempt=:a""",
            s=status, out=j(output), e=error, d=_ms(t0), r=run_id, n=node_id, a=attempt,
        )
        for u in exec_ctx.usage:
            await _record_usage(conn, org_id, run_id, node_id, u)

        locked = await fetch_one(conn, "SELECT status, state FROM runs WHERE id=:id FOR UPDATE", id=run_id)
        if locked["status"] not in ACTIVE:
            return "run-inactive"
        state = locked["state"]
        if status == "failed" and node["onError"] == "fail":
            run_final = "failed"
            await execute(conn, "UPDATE runs SET status='failed', error=:e, finished_at=now() WHERE id=:id",
                          e=f"{node_id}: {error}", id=run_id)
        else:
            ports = default_taken_ports(plan, node_id, status, output)
            to_run, skipped = advance(plan, state, node_id, status, ports)
            for s in skipped:
                await execute(conn, """INSERT INTO node_runs (org_id, run_id, node_id, attempt, status)
                                       VALUES (:o, :r, :n, 1, 'skipped') ON CONFLICT DO NOTHING""",
                              o=org_id, r=run_id, n=s)
            if is_complete(plan, state):
                run_final = final_status(state)
            if run_final:
                await execute(conn, """UPDATE runs SET state=CAST(CAST(:st AS text) AS jsonb),
                                       status=CAST(:fs AS run_status), finished_at=now() WHERE id=:id""",
                              st=j(state), fs=run_final, id=run_id)
            else:
                await execute(conn, "UPDATE runs SET state=CAST(CAST(:st AS text) AS jsonb) WHERE id=:id",
                              st=j(state), id=run_id)

    # ---- 4. after commit: fan out + events ----------------------------------------------
    # Known gap: a crash between the commit above and these enqueues strands children.
    # Phase 3's sweeper re-enqueues "ready but never started" nodes (or switch to an outbox table).
    for child in to_run:
        await redis.enqueue_job("execute_node", org_id, run_id, child, 1, _job_id=f"{run_id}:{child}:1")
    await publish(redis, run_id, "node.status", nodeId=node_id, status=status, attempt=attempt, error=error)
    for s in skipped:
        await publish(redis, run_id, "node.status", nodeId=s, status="skipped")
    if run_final:
        await publish(redis, run_id, "run.status", status=run_final)
    lg.info("node.done", status=status, duration_ms=_ms(t0), next=to_run, skipped=skipped)
    return status


def _backoff(retry: dict, attempt: int) -> float:
    base = retry.get("baseMs", 500) / 1000
    if retry.get("backoff", "exponential") == "fixed":
        return base
    return base * (2 ** (attempt - 1)) * random.uniform(0.5, 1.5)  # exponential + jitter


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


async def _heartbeat(org_id, run_id, node_id, attempt):
    """Scheduler (Phase 3) re-queues nodes whose heartbeat is older than 60 s."""
    while True:
        await asyncio.sleep(15)
        async with tenant_tx(org_id) as conn:
            await execute(conn, """UPDATE node_runs SET heartbeat_at=now()
                                   WHERE run_id=:r AND node_id=:n AND attempt=:a""",
                          r=run_id, n=node_id, a=attempt)


async def _record_usage(conn, org_id, run_id, node_id, u):
    """D3: cost = tokens x versioned price; unknown price -> cost NULL, never block."""
    price = await fetch_one(
        conn,
        """SELECT id, input_per_mtok, output_per_mtok FROM model_prices
           WHERE provider=:p AND model=:m AND effective_from <= now()
             AND (effective_to IS NULL OR effective_to > now())
           ORDER BY effective_from DESC LIMIT 1""",
        p=u["provider"], m=u["model"],
    )
    cost = None
    if price:
        cost = (Decimal(u["prompt_tokens"]) * price["input_per_mtok"]
                + Decimal(u["completion_tokens"]) * price["output_per_mtok"]) / Decimal(1_000_000)
    else:
        log.warning("usage.unknown_price", provider=u["provider"], model=u["model"])
    await execute(
        conn,
        """INSERT INTO usage_events (org_id, run_id, node_id, provider, model, model_price_id,
             prompt_tokens, completion_tokens, cost_usd, latency_ms)
           VALUES (:o, :r, :n, :p, :m, :pid, :pt, :ct, :c, :l)""",
        o=org_id, r=run_id, n=node_id, p=u["provider"], m=u["model"],
        pid=price["id"] if price else None, pt=u["prompt_tokens"], ct=u["completion_tokens"],
        c=cost, l=u["latency_ms"],
    )


class WorkerSettings:
    functions = [execute_node]
    redis_settings = RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    max_jobs = 50          # PRD: 50 concurrent runs per worker node
    job_timeout = 900
    keep_result = 60
