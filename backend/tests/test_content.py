"""Content expectations and failure categories.

The body-based cases use httpx's MockTransport so response size, status and
streaming behavior are fully under the test's control; the connectivity cases
keep using the app's own /demo endpoints.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.models.monitor_check import CheckOutcome, FailureCategory
from app.services.checker import MAX_BODY_BYTES, CheckTarget, run_check
from app.services.http_client import set_transport, stop_client
from tests.conftest import DEMO_BASE


def _mock(body: bytes = b"", status: int = 200, *, slow: bool = False) -> None:
    """Route the shared client at an in-memory response."""

    def handler(request: httpx.Request) -> httpx.Response:
        if slow:
            raise httpx.ReadTimeout("simulated slow body", request=request)
        return httpx.Response(status, content=body)

    set_transport(httpx.MockTransport(handler))


@pytest.fixture
async def mocked():
    await stop_client()
    yield
    # Restore the ASGI transport other tests rely on.
    await stop_client()
    from app.main import app

    set_transport(httpx.ASGITransport(app=app))


# --- legacy behavior: no rule means status-only ----------------------------

async def test_a_monitor_without_a_content_rule_ignores_the_body(mocked) -> None:
    _mock(b'{"status": "degraded"}')
    result = await run_check(CheckTarget(url="https://example.com/health"))
    assert result.outcome == CheckOutcome.UP
    assert result.failure_category is None


async def test_legacy_targets_never_report_a_content_category(mocked) -> None:
    _mock(b"everything is broken", status=500)
    result = await run_check(CheckTarget(url="https://example.com/health"))
    assert result.outcome == CheckOutcome.DOWN
    assert result.failure_category == FailureCategory.STATUS


# --- contains ---------------------------------------------------------------

async def test_contains_passes_when_the_text_is_present(mocked) -> None:
    _mock(b'<html><body>Service is healthy</body></html>')
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "contains", "text": "healthy"},
        )
    )
    assert result.outcome == CheckOutcome.UP
    assert result.failure_category is None


async def test_contains_fails_with_the_content_category(mocked) -> None:
    _mock(b"<html>maintenance mode</html>")
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "contains", "text": "healthy"},
        )
    )
    assert result.outcome == CheckOutcome.DOWN
    assert result.failure_category == FailureCategory.CONTENT
    assert "expected text not found" in (result.error or "")
    # A business-response failure still has a status code and latency.
    assert result.status_code == 200
    assert result.response_ms is not None


async def test_a_wrong_status_is_classified_before_the_content_rule(mocked) -> None:
    _mock(b"healthy", status=503)
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "contains", "text": "healthy"},
        )
    )
    assert result.failure_category == FailureCategory.STATUS
    assert "expected 200, got 503" in (result.error or "")


# --- absent -----------------------------------------------------------------

async def test_absent_passes_when_the_text_is_missing(mocked) -> None:
    _mock(b'{"status": "ok"}')
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "absent", "text": "maintenance"},
        )
    )
    assert result.outcome == CheckOutcome.UP


async def test_absent_fails_when_the_forbidden_text_appears(mocked) -> None:
    _mock(b"Down for maintenance")
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "absent", "text": "maintenance"},
        )
    )
    assert result.outcome == CheckOutcome.DOWN
    assert result.failure_category == FailureCategory.CONTENT
    assert "forbidden text found" in (result.error or "")


# --- read cap -> unverified -------------------------------------------------

async def test_contains_hit_after_the_cap_is_unverified_not_down(mocked) -> None:
    # The needle only exists beyond the bounded prefix: claiming "content
    # failed" would be a guess, so the check is explicitly unverified.
    body = b"x" * MAX_BODY_BYTES + b"healthy"
    _mock(body)
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "contains", "text": "healthy"},
        )
    )
    assert result.outcome == CheckOutcome.DOWN
    assert result.failure_category == FailureCategory.UNVERIFIED
    # The check error states the fact; the rendered summary adds the label.
    assert "read limit" in (result.error or "")
    assert str(MAX_BODY_BYTES // 1024) in result.error
    from app.services.incidents import failure_summary

    rendered = failure_summary(result)
    assert rendered.startswith("Content unverified")
    assert "unverified" in rendered


async def test_contains_within_the_cap_of_a_large_body_still_passes(mocked) -> None:
    body = b"healthy" + b"x" * (MAX_BODY_BYTES * 2)
    _mock(body)
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "contains", "text": "healthy"},
        )
    )
    assert result.outcome == CheckOutcome.UP


async def test_absent_is_unverified_when_the_body_exceeds_the_cap(mocked) -> None:
    body = b"all good so far" + b"x" * MAX_BODY_BYTES
    _mock(body)
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "absent", "text": "maintenance"},
        )
    )
    assert result.failure_category == FailureCategory.UNVERIFIED


async def test_a_body_ending_exactly_on_the_cap_is_not_truncated(mocked) -> None:
    # Exactly the cap, fully read: absence is decidable, no unverified verdict.
    body = b"y" * MAX_BODY_BYTES
    _mock(body)
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            content_condition={"match": "absent", "text": "maintenance"},
        )
    )
    assert result.outcome == CheckOutcome.UP


async def test_no_rule_still_reads_only_the_bounded_prefix(mocked) -> None:
    _mock(b"x" * MAX_BODY_BYTES * 4)
    result = await run_check(CheckTarget(url="https://example.com/health"))
    assert result.outcome == CheckOutcome.UP


# --- connectivity categories ------------------------------------------------

async def test_a_timeout_keeps_its_own_category() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated", request=request)

    set_transport(httpx.MockTransport(handler))
    await stop_client()
    try:
        result = await run_check(
            CheckTarget(url="https://example.com/health", timeout_seconds=1)
        )
    finally:
        await stop_client()
        from app.main import app

        set_transport(httpx.ASGITransport(app=app))
    assert result.failure_category == FailureCategory.TIMEOUT
    assert "Timeout" in (result.error or "")


async def test_a_timeout_while_reading_the_body_is_still_a_timeout(mocked) -> None:
    """Headers arrived in time but the body stalls: the read honors the same
    request timeout and is reported as a connectivity timeout, not content."""

    class StallStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ReadTimeout("body stalled")
            yield  # async generator marker

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=StallStream(), headers={"content-length": "999"}
        )

    set_transport(httpx.MockTransport(handler))
    result = await run_check(
        CheckTarget(
            url="https://example.com/health",
            timeout_seconds=1,
            content_condition={"match": "contains", "text": "healthy"},
        )
    )
    assert result.outcome == CheckOutcome.DOWN
    assert result.failure_category == FailureCategory.TIMEOUT


async def test_a_connection_failure_is_a_connection_category() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 111] Connection refused", request=request)

    set_transport(httpx.MockTransport(handler))
    await stop_client()
    try:
        result = await run_check(CheckTarget(url="https://example.com/health"))
    finally:
        await stop_client()
        from app.main import app

        set_transport(httpx.ASGITransport(app=app))
    assert result.failure_category == FailureCategory.CONNECTION
    assert result.error == "Connection refused"


async def test_a_private_target_is_a_connection_category() -> None:
    # SSRF refusal happens before any request, but is still connectivity.
    result = await run_check(CheckTarget(url="http://169.254.169.254/latest/"))
    assert result.failure_category == FailureCategory.CONNECTION


async def test_the_demo_app_still_drives_real_checks() -> None:
    # Sanity: with no mock, the ASGI transport serves the bundled endpoints.
    result = await run_check(CheckTarget(url=f"{DEMO_BASE}/demo/healthy"))
    assert result.outcome == CheckOutcome.UP
    assert result.failure_category is None


# --- API surface ------------------------------------------------------------

def test_the_api_accepts_a_content_rule_and_records_the_category(
    auth_client: TestClient, make_monitor
) -> None:
    monitor = make_monitor(
        "/demo/healthy",
        content_condition={"match": "contains", "text": "never-in-the-body"},
    )
    assert monitor["content_condition"] == {
        "match": "contains",
        "text": "never-in-the-body",
    }

    run = auth_client.post(f"/api/monitors/{monitor['id']}/check").json()
    assert run["outcome"] == "down"
    assert run["failure_category"] == "content"

    check = auth_client.get(f"/api/monitors/{monitor['id']}/checks").json()["items"][0]
    assert check["failure_category"] == "content"


def test_a_matching_rule_passes_end_to_end(auth_client: TestClient, make_monitor) -> None:
    monitor = make_monitor(
        "/demo/healthy",
        content_condition={"match": "contains", "text": "ok"},
    )
    run = auth_client.post(f"/api/monitors/{monitor['id']}/check").json()
    assert run["outcome"] == "up"
    assert run["failure_category"] is None


def test_the_rule_can_be_removed_and_legacy_behavior_returns(
    auth_client: TestClient, make_monitor
) -> None:
    monitor = make_monitor(
        "/demo/healthy",
        content_condition={"match": "contains", "text": "never-in-the-body"},
    )
    assert auth_client.post(f"/api/monitors/{monitor['id']}/check").json()["outcome"] == "down"

    patched = auth_client.patch(
        f"/api/monitors/{monitor['id']}", json={"content_condition": None}
    ).json()
    assert patched["content_condition"] is None
    assert auth_client.post(f"/api/monitors/{monitor['id']}/check").json()["outcome"] == "up"


def test_invalid_content_conditions_are_rejected(auth_client: TestClient) -> None:
    base = {
        "name": "Rule monitor",
        "url": f"{DEMO_BASE}/demo/healthy",
        "interval_seconds": 60,
    }
    bad_rules = [
        {"match": "regex", "text": "x"},       # unknown mode
        {"match": "contains", "text": ""},      # empty needle
        {"match": "contains"},                  # missing text
        {"text": "x"},                           # missing mode
    ]
    for rule in bad_rules:
        response = auth_client.post("/api/monitors", json={**base, "content_condition": rule})
        assert response.status_code == 422, rule


def test_an_incident_carries_the_category_and_the_alert_renders_it(
    auth_client: TestClient, make_monitor
) -> None:
    from app.models import Incident, Monitor
    from app.services.incidents import category_label
    from app.services.notifications import build_alert

    monitor = make_monitor(
        "/demo/healthy",
        failure_threshold=1,
        content_condition={"match": "contains", "text": "never-in-the-body"},
    )
    auth_client.post(f"/api/monitors/{monitor['id']}/check")

    incident = auth_client.get(f"/api/monitors/{monitor['id']}/incidents").json()["items"][0]
    assert incident["failure_category"] == "content"
    # The reason is a sanitized category summary — no body excerpt.
    assert "never-in-the-body" not in incident["reason"]
    assert incident["reason"].startswith(category_label("content"))

    from app.db.session import SessionLocal

    with SessionLocal() as db:
        row = db.get(Incident, incident["id"])
        from app.models import Monitor

        alert = build_alert(db.get(Monitor, monitor["id"]), row, recovered=False)
    assert "Failure category" in alert.body
    assert category_label("content") in alert.body
    assert alert.payload["failure_category"] == "content"
    # The configured needle is configuration, not something the alert leaks.
    assert "never-in-the-body" not in alert.body


def test_a_200_fallback_page_passes_status_only_but_fails_a_content_rule(
    auth_client: TestClient, make_monitor
) -> None:
    """The motivating scenario: HTTP 200 with a degraded body."""
    plain = make_monitor("/demo/degraded-page", name="Status only")
    assert auth_client.post(f"/api/monitors/{plain['id']}/check").json()["outcome"] == "up"

    guarded = make_monitor(
        "/demo/degraded-page",
        name="Content guarded",
        content_condition={"match": "contains", "text": "Service is healthy"},
    )
    run = auth_client.post(f"/api/monitors/{guarded['id']}/check").json()
    assert run["status_code"] == 200
    assert run["outcome"] == "down"
    assert run["failure_category"] == "content"


def test_an_absent_rule_catches_the_fallback_notice(
    auth_client: TestClient, make_monitor
) -> None:
    monitor = make_monitor(
        "/demo/degraded-page",
        content_condition={"match": "absent", "text": "temporarily unavailable"},
    )
    run = auth_client.post(f"/api/monitors/{monitor['id']}/check").json()
    assert run["failure_category"] == "content"


def test_connectivity_and_content_failures_open_differently_labelled_incidents(
    auth_client: TestClient, make_monitor
) -> None:
    unreachable = make_monitor("/demo/error", name="Downstream", failure_threshold=1)
    wrong_body = make_monitor(
        "/demo/degraded-page",
        name="Edge fallback",
        failure_threshold=1,
        content_condition={"match": "contains", "text": "Service is healthy"},
    )
    auth_client.post(f"/api/monitors/{unreachable['id']}/check")
    auth_client.post(f"/api/monitors/{wrong_body['id']}/check")

    reasons = {
        item["reason"]
        for item in auth_client.get("/api/incidents").json()["items"]
    }
    assert any(reason.startswith("Unexpected HTTP status") for reason in reasons)
    assert any(reason.startswith("Content check failed") for reason in reasons)
