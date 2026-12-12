"""Database access shared by the engine API and the workers.

Every tenant query MUST go through tenant_tx(), which opens a transaction and sets
app.tenant_id for that transaction only (set_config(..., true) == SET LOCAL).
Postgres RLS then filters every row — wall #3 in the PRD's tenant-isolation model.
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

_engine = None


def engine():
    global _engine
    if _engine is None:
        _engine = create_async_engine(os.environ["ENGINE_DB_URL"], pool_size=10, pool_pre_ping=True)
    return _engine


@asynccontextmanager
async def tenant_tx(org_id: str):
    async with engine().begin() as conn:  # commits on success, rolls back on exception
        await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(org_id)})
        yield conn


async def fetch_one(conn: AsyncConnection, sql: str, **params):
    row = (await conn.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def fetch_all(conn: AsyncConnection, sql: str, **params):
    return [dict(r) for r in (await conn.execute(text(sql), params)).mappings().all()]


async def execute(conn: AsyncConnection, sql: str, **params):
    return await conn.execute(text(sql), params)


def j(value) -> str:
    """Serialize for a CAST(CAST(:x AS text) AS jsonb) parameter.

    The double cast matters: SQLAlchemy's asyncpg driver registers a JSON codec, so a
    parameter typed as jsonb would be JSON-encoded twice. Typed as text, it is passed as-is.
    """
    return json.dumps(value, default=str)
