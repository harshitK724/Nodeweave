"""Node executors. Each takes (rendered_config, exec_ctx) and returns a JSON-able output dict.

Raise RetryableError for transient failures (429, 5xx, timeouts) so the worker retries;
any other exception is treated as permanent.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core.expressions import evaluate


class RetryableError(Exception):
    pass


@dataclass
class ExecContext:
    org_id: str
    run_id: str
    node_id: str
    trigger: dict
    expr_ctx: dict                      # {"nodes": {...}, "trigger": {...}} for conditions
    usage: list = field(default_factory=list)  # usage records collected by LLM nodes


Executor = Callable[[dict, ExecContext], Awaitable[dict]]


async def trigger_exec(cfg: dict, ctx: ExecContext) -> dict:
    return ctx.trigger


async def transform_exec(cfg: dict, ctx: ExecContext) -> dict:
    # config already rendered by the worker, so {{templates}} are resolved here
    return {"value": cfg["output"]} if not isinstance(cfg["output"], dict) else cfg["output"]


async def if_exec(cfg: dict, ctx: ExecContext) -> dict:
    # The raw (unrendered) expression is evaluated against upstream outputs.
    return {"result": evaluate(cfg["expr"], ctx.expr_ctx)}


async def delay_exec(cfg: dict, ctx: ExecContext) -> dict:
    # Fine for short delays. Phase 3: long delays should re-enqueue with _defer_by instead.
    await asyncio.sleep(int(cfg["ms"]) / 1000)
    return {"sleptMs": cfg["ms"]}


def registry() -> dict[str, Executor]:
    from .http import http_exec
    from .llm import llm_exec

    return {
        "trigger.manual": trigger_exec,
        "trigger.webhook": trigger_exec,
        "transform": transform_exec,
        "logic.if": if_exec,
        "delay": delay_exec,
        "http.request": http_exec,
        "llm.chat": llm_exec,
    }


# Nodes whose config must NOT be template-rendered before execution
RAW_CONFIG_TYPES = {"logic.if"}

__all__ = ["ExecContext", "RetryableError", "registry", "RAW_CONFIG_TYPES", "Any"]
