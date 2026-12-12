"""Tests for slowapi rate limiting and OTP per-email cooldown."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from app.common.dependencies import get_otp_service
from app.common.rate_limit import get_client_ip, limiter
from app.features.users.services.otp_service import OTPService
from app.main import app


def _make_request(headers: dict[str, str] | None = None, host: str = "127.0.0.1") -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/magic-link/request",
        "headers": raw_headers,
        "client": (host, 12345),
    }
    return Request(scope)


def test_get_client_ip_respects_x_forwarded_for():
    req = _make_request({"X-Forwarded-For": "203.0.113.10, 10.0.0.1"}, host="10.0.0.1")
    assert get_client_ip(req) == "203.0.113.10"

    req_no_xff = _make_request({}, host="198.51.100.5")
    assert get_client_ip(req_no_xff) == "198.51.100.5"


@pytest.mark.asyncio
async def test_slowapi_rate_limit_magic_link_request():
    limiter.reset()

    mock_otp_service = MagicMock()
    mock_otp_service.request_magic_link = AsyncMock(return_value=SimpleNamespace(id=1))
    app.dependency_overrides[get_otp_service] = lambda: mock_otp_service

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers_ip1 = {"X-Forwarded-For": "203.0.113.50"}
            payload = {"email": "user@example.com", "type": "sign_in"}

            for _ in range(3):
                resp = await client.post(
                    "/api/v1/auth/magic-link/request", json=payload, headers=headers_ip1
                )
                assert resp.status_code == 200

            # 4th request within 1 minute from same IP should be rate-limited
            blocked = await client.post(
                "/api/v1/auth/magic-link/request", json=payload, headers=headers_ip1
            )
            assert blocked.status_code == 429
            body = blocked.json()
            assert body["status_code"] == 429
            assert "Too many requests" in body["details"]

            # Different IP is not blocked by slowapi
            other_ip = await client.post(
                "/api/v1/auth/magic-link/request",
                json=payload,
                headers={"X-Forwarded-For": "203.0.113.51"},
            )
            assert other_ip.status_code == 200
    finally:
        app.dependency_overrides.clear()
        limiter.reset()


@pytest.mark.asyncio
async def test_otp_service_per_email_cooldown():
    recent_otp = SimpleNamespace(
        created_at=datetime.now(timezone.utc) - timedelta(seconds=15)
    )
    session = MagicMock()
    user_res = MagicMock()
    user_res.scalar_one_or_none.return_value = 1
    otp_res = MagicMock()
    otp_res.scalar_one_or_none.return_value = recent_otp
    session.execute = AsyncMock(side_effect=[user_res, otp_res])

    service = OTPService(session=session, email_service=MagicMock())
    with pytest.raises(HTTPException) as exc_info:
        await service.request_magic_link("collinsxnnanna@gmail.com", "sign_in")

    assert exc_info.value.status_code == 429
    assert "Retry-After" in (exc_info.value.headers or {})


@pytest.mark.asyncio
async def test_otp_service_blocks_unknown_email():
    session = MagicMock()
    user_res = MagicMock()
    user_res.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=user_res)

    email_service = MagicMock()
    service = OTPService(session=session, email_service=email_service)

    for call in (
        service.request_otp("unknown@example.com"),
        service.request_password_reset_otp("unknown@example.com"),
        service.request_magic_link("unknown@example.com", "sign_in"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await call
        assert exc_info.value.status_code == 404

    email_service.send_email.assert_not_called()

