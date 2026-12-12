"""http.request node, with an SSRF guard (PRD: block private ranges + cloud metadata)."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

import httpx

from . import ExecContext, RetryableError

MAX_BODY_BYTES = 1_000_000


async def _assert_public(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError(f"only http(s) URLs are allowed: {url}")
    infos = await asyncio.get_running_loop().getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified:
            raise ValueError(f"blocked address {ip} for host {u.hostname}")
    # Known gap: DNS rebinding between this check and the request. Phase 4: pin the
    # resolved IP with a custom httpx transport, or route egress through a proxy.


async def http_exec(cfg: dict, ctx: ExecContext) -> dict:
    await _assert_public(cfg["url"])
    body = cfg.get("body")
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        try:
            resp = await client.request(
                cfg["method"], cfg["url"], headers=cfg.get("headers") or {},
                json=body if isinstance(body, (dict, list)) else None,
                content=body if isinstance(body, str) else None,
            )
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            raise RetryableError(str(e))
    if resp.status_code == 429 or resp.status_code >= 500:
        raise RetryableError(f"HTTP {resp.status_code}")
    raw = resp.content[:MAX_BODY_BYTES]
    try:
        parsed = resp.json() if "json" in resp.headers.get("content-type", "") else raw.decode(errors="replace")
    except ValueError:
        parsed = raw.decode(errors="replace")
    return {"status": resp.status_code, "headers": dict(resp.headers), "body": parsed}
