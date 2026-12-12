"""Live run events on Redis pub/sub channel run:{id} (D2: node-level status only in v1).

Every event has `type` and a per-run `seq`, so v1.1 can add `node.token` without
breaking clients, and the browser can drop out-of-order/duplicate messages.
"""
import json
import time


async def publish(redis, run_id: str, type_: str, **fields):
    seq = await redis.incr(f"run:{run_id}:seq")
    await redis.expire(f"run:{run_id}:seq", 86400)
    event = {"type": type_, "seq": seq, "runId": run_id, "ts": time.time(), **fields}
    await redis.publish(f"run:{run_id}", json.dumps(event, default=str))
