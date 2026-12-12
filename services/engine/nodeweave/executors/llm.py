"""llm.chat node via LangChain, with token/latency capture (FR-15, D3).

LLM_MODE=mock (default) returns a fake reply with no network call, so you can build and test
the whole engine without spending money (PRD risk table).
"""
from __future__ import annotations

import os
import time

from . import ExecContext, RetryableError


def _mock(cfg: dict) -> tuple[str, int, int]:
    prompt = cfg["prompt"]
    text = f"[mock reply] {prompt[:200]}"
    return text, max(1, len(prompt) // 4), max(1, len(text) // 4)


async def _live(cfg: dict) -> tuple[str, int, int]:
    from langchain.chat_models import init_chat_model  # imported lazily: heavy

    # Phase 4 replaces env keys with the per-tenant credential vault (credentialId).
    model = init_chat_model(
        cfg["model"],
        model_provider={"google": "google_genai"}.get(cfg["provider"], cfg["provider"]),
        temperature=cfg.get("temperature", 0.2),
        max_tokens=cfg.get("maxTokens", 1024),
    )
    messages = ([("system", cfg["system"])] if cfg.get("system") else []) + [("human", cfg["prompt"])]
    try:
        msg = await model.ainvoke(messages)
    except Exception as e:  # provider SDKs raise their own types; classify by status code
        status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
        if status == 429 or (status and status >= 500):
            raise RetryableError(str(e))
        raise
    usage = getattr(msg, "usage_metadata", None) or {}
    return msg.content if isinstance(msg.content, str) else str(msg.content), \
        usage.get("input_tokens", 0), usage.get("output_tokens", 0)


async def llm_exec(cfg: dict, ctx: ExecContext) -> dict:
    t0 = time.perf_counter()
    if os.environ.get("LLM_MODE", "mock") == "mock" or cfg["provider"] == "mock":
        text, pin, pout = _mock(cfg)
        provider, model = "mock", "mock-1"
    else:
        text, pin, pout = await _live(cfg)
        provider, model = cfg["provider"], cfg["model"]
    latency_ms = int((time.perf_counter() - t0) * 1000)
    ctx.usage.append({"provider": provider, "model": model, "prompt_tokens": pin,
                      "completion_tokens": pout, "latency_ms": latency_ms})
    return {"text": text, "usage": {"input": pin, "output": pout}, "model": model}
