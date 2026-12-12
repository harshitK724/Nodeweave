"""Engine API — internal only (never exposed publicly). The gateway calls it with a
short-lived internal JWT carrying tenant_id and user_id (PRD: "Service trust")."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

import jwt
from arq import create_pool
from arq.connections import RedisSettings
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from ..core.graph import compile_plan, validate
from ..core.scheduler import initial_state
from ..db import execute, fetch_one, j, tenant_tx
from ..events import publish


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.arq = await create_pool(RedisSettings.from_dsn(os.environ["REDIS_URL"]))
    yield
    await app.state.arq.close()


app = FastAPI(title="Nodeweave engine", lifespan=lifespan)


class Caller(BaseModel):
    tenant_id: str
    user_id: str | None = None


def caller(authorization: str = Header(...)) -> Caller:
    try:
        claims = jwt.decode(
            authorization.removeprefix("Bearer "),
            os.environ["INTERNAL_JWT_SECRET"],
            algorithms=["HS256"],
            audience="engine",
        )
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"bad internal token: {e}")
    return Caller(tenant_id=claims["tenant_id"], user_id=claims.get("user_id"))


@app.get("/health")
async def health():
    return {"ok": True}


class ValidateBody(BaseModel):
    definition: dict


@app.post("/internal/validate")
async def validate_definition(body: ValidateBody, who: Caller = Depends(caller)):
    errors = validate(body.definition)
    return {"errors": errors, "compiled": None if errors else compile_plan(body.definition)}


class StartRunBody(BaseModel):
    workflowId: str
    triggerType: str = "manual"
    payload: dict = Field(default_factory=dict)


@app.post("/internal/runs", status_code=202)
async def start_run(body: StartRunBody, who: Caller = Depends(caller)):
    async with tenant_tx(who.tenant_id) as conn:
        wf = await fetch_one(
            conn,
            """SELECT w.active_version_id, v.compiled FROM workflows w
               JOIN workflow_versions v ON v.id = w.active_version_id
               WHERE w.id = :id AND w.deleted_at IS NULL""",
            id=body.workflowId,
        )
        if not wf:
            raise HTTPException(404, "workflow not found or not published")
        plan = wf["compiled"]
        run = await fetch_one(
            conn,
            """INSERT INTO runs (org_id, workflow_version_id, trigger_type, trigger_payload, state)
               VALUES (:org, :v, :tt, CAST(CAST(:p AS text) AS jsonb), CAST(CAST(:s AS text) AS jsonb)) RETURNING id""",
            org=who.tenant_id, v=wf["active_version_id"], tt=body.triggerType,
            p=j(body.payload), s=j(initial_state(plan)),
        )
    run_id = str(run["id"])
    # Enqueue AFTER commit so a worker can never pick up a job for a run it can't see yet.
    for node_id in plan["roots"]:
        await app.state.arq.enqueue_job(
            "execute_node", who.tenant_id, run_id, node_id, 1, _job_id=f"{run_id}:{node_id}:1"
        )
    await publish(app.state.arq, run_id, "run.status", status="queued")
    return {"runId": run_id, "status": "queued"}


@app.post("/internal/runs/{run_id}/cancel")
async def cancel_run(run_id: str, who: Caller = Depends(caller)):
    async with tenant_tx(who.tenant_id) as conn:
        res = await execute(
            conn,
            """UPDATE runs SET status='cancelled', finished_at=now()
               WHERE id=:id AND status IN ('queued','running')""",
            id=run_id,
        )
    if res.rowcount == 0:
        raise HTTPException(409, "run is not active")
    await publish(app.state.arq, run_id, "run.status", status="cancelled")
    return {"ok": True}
