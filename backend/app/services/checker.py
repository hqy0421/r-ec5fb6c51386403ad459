"""The check engine: one HTTP request, classified.

Everything here is pure with respect to the database — it takes a target and
returns a result — which is what makes the engine straightforward to test and
lets the scheduler decide when and how often it runs.

A check has two layers of expectation:

* **connectivity** — DNS, TLS, the TCP connection and the request timeout;
* **business response** — the HTTP status and, when the monitor defines one,
  the content rule evaluated against a bounded prefix of the body.

Failures carry a ``failure_category`` so an incident can say whether the
service was unreachable or reachable but answering wrongly. When the body
cannot be fully verified within the read cap, the result is explicitly
*unverified* rather than a guess either way.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings
from app.core.net import UnsafeTargetError, validate_target
from app.models.monitor_check import CheckOutcome, FailureCategory
from app.services.content import ContentCondition, evaluate_content
from app.services.http_client import get_client

logger = logging.getLogger("pulsewatch.checker")

# Response bodies are not stored, but a monitor could point at a huge file;
# reading it would waste time and memory that the check does not need. The
# content rule is decided within this same prefix.
MAX_BODY_BYTES = 64 * 1024


@dataclass(slots=True)
class CheckTarget:
    """What a check needs to know. Mirrors the monitor row's relevant fields."""

    url: str
    method: str = "GET"
    headers: dict[str, str] | None = None
    timeout_seconds: float = 10.0
    expected_status: int = 200
    degraded_ms: int = 1500
    # None keeps the historical status-only behavior.
    content_condition: ContentCondition | None = None


@dataclass(slots=True)
class CheckResult:
    outcome: CheckOutcome
    status_code: int | None = None
    response_ms: int | None = None
    error: str | None = None
    failure_category: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome in (CheckOutcome.UP, CheckOutcome.DEGRADED)

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": str(self.outcome),
            "status_code": self.status_code,
            "response_ms": self.response_ms,
            "error": self.error,
            "failure_category": self.failure_category,
        }


async def run_check(target: CheckTarget) -> CheckResult:
    """Perform one check. Never raises: a failure *is* the result."""
    try:
        url = validate_target(target.url)
    except UnsafeTargetError as exc:
        return CheckResult(
            CheckOutcome.DOWN, error=str(exc)[:255],
            failure_category=FailureCategory.CONNECTION,
        )

    timeout = min(target.timeout_seconds, settings.max_check_timeout_seconds)
    client = get_client()
    started = time.perf_counter()

    try:
        request = client.build_request(
            target.method.upper(),
            url,
            headers=target.headers or None,
            timeout=timeout,
        )
        response = await client.send(request, stream=True)
        try:
            # Bounded prefix: the body is not stored, but time-to-first-byte
            # alone would understate a slow endpoint, and the content rule
            # needs something to match against.
            body, truncated = await _read_body_prefix(response)
        finally:
            await response.aclose()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
    except httpx.TimeoutException:
        return CheckResult(
            CheckOutcome.DOWN,
            response_ms=int((time.perf_counter() - started) * 1000),
            error=f"Timeout after {timeout:g}s",
            failure_category=FailureCategory.TIMEOUT,
        )
    except httpx.TooManyRedirects:
        return CheckResult(
            CheckOutcome.DOWN, error="Too many redirects",
            failure_category=FailureCategory.CONNECTION,
        )
    except httpx.ConnectError as exc:
        return CheckResult(
            CheckOutcome.DOWN, error=_connection_error(exc),
            failure_category=FailureCategory.CONNECTION,
        )
    except httpx.HTTPError as exc:
        return CheckResult(
            CheckOutcome.DOWN, error=f"{type(exc).__name__}: {exc}"[:255],
            failure_category=FailureCategory.CONNECTION,
        )
    except Exception as exc:  # noqa: BLE001 - an unexpected bug is a down check, not a crash
        logger.exception("Unexpected error checking %s", target.url)
        return CheckResult(
            CheckOutcome.DOWN, error=f"Check failed: {type(exc).__name__}",
            failure_category=FailureCategory.UNVERIFIED,
        )

    if response.status_code != target.expected_status:
        # Reachable, but the business response is wrong: distinct from a
        # connectivity failure.
        return CheckResult(
            CheckOutcome.DOWN,
            status_code=response.status_code,
            response_ms=elapsed_ms,
            error=f"expected {target.expected_status}, got {response.status_code}",
            failure_category=FailureCategory.STATUS,
        )

    if target.content_condition is not None:
        content_failure = _content_failure(target.content_condition, body, truncated)
        if content_failure is not None:
            error, category = content_failure
            return CheckResult(
                CheckOutcome.DOWN,
                status_code=response.status_code,
                response_ms=elapsed_ms,
                error=error,
                failure_category=category,
            )

    outcome = CheckOutcome.DEGRADED if elapsed_ms > target.degraded_ms else CheckOutcome.UP
    return CheckResult(
        outcome, status_code=response.status_code, response_ms=elapsed_ms
    )


async def _read_body_prefix(response: httpx.Response) -> tuple[bytes, bool]:
    """Read at most ``MAX_BODY_BYTES``; report whether more bytes remained.

    A chunk boundary cannot distinguish "one big chunk, fully read" from
    "stream stopped at the cap", so truncation is decided against the
    Content-Length when present, and against actual bytes read otherwise
    (chunked transfer encoding has no declared length).
    """
    body = bytearray()
    truncated = False
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) >= MAX_BODY_BYTES:
            # Hold exactly the cap regardless of how the transport chunked the
            # stream: a single oversized mock chunk must not smuggle bytes past
            # the prefix the content rule is allowed to see.
            del body[MAX_BODY_BYTES:]
            break

    if len(body) < MAX_BODY_BYTES:
        truncated = False
    else:
        declared_length = response.headers.get("content-length")
        if declared_length is not None:
            try:
                truncated = int(declared_length) > MAX_BODY_BYTES
            except ValueError:
                # A malformed header must not crash a check; treat the cap as
                # potentially incomplete rather than guessing.
                truncated = True
        else:
            # Chunked/unknown length: stopping at the cap means the verdict is
            # undecidable. Draining to completion would defeat the cap.
            truncated = True
    return bytes(body), truncated


def _content_failure(
    condition: ContentCondition, body: bytes, truncated: bool
) -> tuple[str, FailureCategory] | None:
    """Return (message, category) when the rule fails or cannot be decided."""
    verdict = evaluate_content(body, condition, truncated=truncated)
    cap_kib = MAX_BODY_BYTES // 1024

    if condition["match"] == "contains":
        if verdict.matched:
            return None
        if not verdict.decided:
            return (
                f"response exceeded the {cap_kib} KiB read limit "
                "before the expected text was found",
                FailureCategory.UNVERIFIED,
            )
        return (
            "expected text not found in response body",
            FailureCategory.CONTENT,
        )

    # absent
    if verdict.matched:
        return (
            "forbidden text found in response body",
            FailureCategory.CONTENT,
        )
    if not verdict.decided:
        return (
            f"response exceeded the {cap_kib} KiB read limit; "
            "absence could not be confirmed",
            FailureCategory.UNVERIFIED,
        )
    return None


def _connection_error(exc: httpx.ConnectError) -> str:
    text = str(exc)
    if "Name or service not known" in text or "nodename nor servname" in text:
        return "DNS lookup failed"
    if "Connection refused" in text:
        return "Connection refused"
    if "certificate" in text.lower():
        return "TLS certificate error"
    return f"Connection failed: {text}"[:255]
