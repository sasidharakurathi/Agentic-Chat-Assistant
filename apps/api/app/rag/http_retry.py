"""Retry for the paid HTTP APIs ingestion calls (Voyage, Anthropic).

Both rate-limit, and both are occasionally overloaded. Without a retry a 429
during a large upload lost that request outright: a failed embedding batch
failed the whole source, and a failed context call silently left its chunk
without context. This retries what is worth retrying (rate limits, overload,
5xx, timeouts, dropped connections), honours `Retry-After` when the server
sends one, and otherwise backs off exponentially with jitter, so parallel
requests don't all come back at the same instant.

A rate limit (429) gets more patience than other failures: limits are usually per
minute (a Voyage account without a payment method allows 3 requests a minute), so
giving up after five quick attempts, about 15 seconds, failed sources and eval runs
that a minute's wait would have saved. A 429 is retried until RATE_LIMIT_WAIT_S of
waiting has passed, whatever the attempt count.

At most `settings.provider_max_in_flight` callers per process talk to one
host at a time, retries included (`_gate`). Ten indexing jobs each calling
Voyage at once all ran into its limit together and gave up together; now
they take turns, and a turn waited for doesn't count as waiting out a limit.
"""

from __future__ import annotations

import asyncio
import random
import weakref
from typing import Any

import httpx

from app.config import settings
from app.logging import get_logger

log = get_logger(__name__)

#: 408 timeout, 409 conflict (Anthropic uses it for transient lock errors),
#: 429 rate limited, 5xx server errors, 529 Anthropic "overloaded".
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
MAX_ATTEMPTS = 5
BASE_DELAY_S = 1.0
MAX_DELAY_S = 30.0
RATE_LIMITED = 429
#: How long 429s are waited out in total: one full per-minute window, and a little.
RATE_LIMIT_WAIT_S = 65.0

# A seam for tests, so a retry does not really sleep.
_sleep = asyncio.sleep

#: One gate per host, per event loop: an asyncio semaphore belongs to the loop
#: it was first used in (each test has its own loop; the worker has one).
_gates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = (
    weakref.WeakKeyDictionary()
)


def _gate(host: str) -> asyncio.Semaphore:
    per_host = _gates.setdefault(asyncio.get_running_loop(), {})
    if host not in per_host:
        per_host[host] = asyncio.Semaphore(settings.provider_max_in_flight)
    return per_host[host]


def _backoff(attempt: int) -> float:
    ceiling = min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1))
    return ceiling * (0.5 + random.random() / 2)


def _retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("retry-after")
    if raw is None:
        return None
    try:
        return min(MAX_DELAY_S, max(0.0, float(raw)))
    except ValueError:
        return None  # an HTTP date: rare enough to fall back to backoff


async def post_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    attempts: int = MAX_ATTEMPTS,
    rate_limit_wait_s: float = RATE_LIMIT_WAIT_S,
    **kwargs: Any,
) -> httpx.Response:
    """`client.post`, retried. Returns the last response (the caller decides
    what a non-2xx means) or raises the last transport error. Other failures
    stop after `attempts`; a 429 keeps being retried until `rate_limit_wait_s`
    of waiting has passed. Waits its turn at the host's gate first."""
    async with _gate(httpx.URL(url).host):
        return await _post(client, url, attempts, rate_limit_wait_s, **kwargs)


async def _post(
    client: httpx.AsyncClient,
    url: str,
    attempts: int,
    rate_limit_wait_s: float,
    **kwargs: Any,
) -> httpx.Response:
    attempt, waited = 0, 0.0
    while True:
        attempt += 1
        try:
            resp = await client.post(url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if attempt >= attempts:
                raise
            delay, why = _backoff(attempt), type(exc).__name__
        else:
            if resp.status_code not in RETRY_STATUSES:
                return resp
            if resp.status_code == RATE_LIMITED:
                if waited >= rate_limit_wait_s:
                    return resp
            elif attempt >= attempts:
                return resp
            delay, why = _retry_after(resp) or _backoff(attempt), str(resp.status_code)
            if resp.status_code == RATE_LIMITED:
                delay = min(delay, max(1.0, rate_limit_wait_s - waited))
        log.info("http_retry", host=httpx.URL(url).host, reason=why, attempt=attempt, delay_s=delay)
        await _sleep(delay)
        waited += delay


__all__ = ["MAX_ATTEMPTS", "RATE_LIMIT_WAIT_S", "RETRY_STATUSES", "post_with_retry"]
