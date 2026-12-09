"""Tests for Google Play billing verification endpoint and service."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.common.config import Settings
from app.common.dependencies import get_billing_service
from app.common.deps import get_current_active_user
from app.core.models.credit import CreditTransactionType
from app.features.billing.billing_service import (
    BillingService,
    resolve_credits_for_product,
)
from app.features.billing.google_play_service import GooglePlayService
from app.features.billing.schemas import BillingVerifyRequest
from app.features.credits.credit_service import DuplicateTransactionError
from app.main import app


def _make_settings(**overrides) -> Settings:
    defaults = {
        "SECRET_KEY": "test-secret",
        "GOOGLE_PLAY_PACKAGE_NAME": "com.learnitin.learnitin",
        "GOOGLE_PLAY_MOCK": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_resolve_credits_for_product():
    assert resolve_credits_for_product("2000_credits") == 2000
    assert resolve_credits_for_product("500_credits") == 500
    assert resolve_credits_for_product("1500_credits") == 1500
    assert resolve_credits_for_product("credits_750") == 750

    with pytest.raises(HTTPException) as exc_info:
        resolve_credits_for_product("0_credits")
    assert exc_info.value.status_code == 400

    with pytest.raises(HTTPException) as exc_info:
        resolve_credits_for_product("premium_monthly")
    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_google_play_service_mock_mode():
    gp = GooglePlayService(_make_settings(GOOGLE_PLAY_MOCK=True))
    result = await gp.verify_product("2000_credits", "tok_1234567890abcdef")
    assert result["purchaseState"] == 0
    assert "orderId" in result


@pytest.mark.asyncio
async def test_verify_and_award_credits_success():
    credit_service = MagicMock()
    credit_service.get_by_idempotency_key = AsyncMock(return_value=None)
    credit_service.add_credits = AsyncMock(return_value=SimpleNamespace(id=42))
    credit_service.commit_all = AsyncMock()
    credit_service.get_balance = AsyncMock(return_value=2100)

    google_play_service = MagicMock()
    google_play_service.verify_product = AsyncMock(
        return_value={
            "purchaseState": 0,
            "acknowledgementState": 0,
            "orderId": "GPA.1234-5678-9012-34567",
        }
    )
    google_play_service.acknowledge_product = AsyncMock()

    service = BillingService(
        credit_service=credit_service,
        google_play_service=google_play_service,
        settings=_make_settings(),
    )

    token = "kkjmnemlmkjnnolmlmbecgdi.AO-J1OwoINRRW-YaPn8I6yzqMpqIJ10cXss4zqqIFY6vKV1nn4xm1dyUeYx4fHhA_X48S79-98ptLzO1aUTK6xuSQwHKe1j2XOkUDKtqXg9vaPUA-QqSNEs"
    req = BillingVerifyRequest(
        purchase_token=token,
        product_id="2000_credits",
        package_name="com.learnitin.learnitin",
    )

    res = await service.verify_and_award_credits(user_id=2, request=req)

    assert res.verified is True
    assert res.credits_awarded == 2000
    assert res.balance == 2100
    assert res.transaction_id == 42
    assert res.order_id == "GPA.1234-5678-9012-34567"

    credit_service.add_credits.assert_awaited_once_with(
        user_id=2,
        amount=2000,
        transaction_type=CreditTransactionType.PURCHASE,
        description="Purchased 2000 credits (2000_credits)",
        reference_id="GPA.1234-5678-9012-34567",
        reference_type="google_play_purchase",
        idempotency_key=token,
    )
    credit_service.commit_all.assert_awaited_once()
    google_play_service.acknowledge_product.assert_awaited_once()


@pytest.mark.asyncio
async def test_verify_and_award_credits_duplicate_token():
    credit_service = MagicMock()
    credit_service.get_by_idempotency_key = AsyncMock(
        return_value=SimpleNamespace(id=10, user_id=2)
    )
    google_play_service = MagicMock()
    google_play_service.verify_product = AsyncMock()

    service = BillingService(
        credit_service=credit_service,
        google_play_service=google_play_service,
        settings=_make_settings(),
    )

    req = BillingVerifyRequest(
        purchase_token="dup_token",
        product_id="2000_credits",
        package_name="com.learnitin.learnitin",
    )

    with pytest.raises(DuplicateTransactionError) as exc_info:
        await service.verify_and_award_credits(user_id=2, request=req)

    assert exc_info.value.status_code == 409
    google_play_service.verify_product.assert_not_called()


@pytest.mark.asyncio
async def test_verify_and_award_credits_invalid_package_name():
    service = BillingService(
        credit_service=MagicMock(),
        google_play_service=MagicMock(),
        settings=_make_settings(),
    )

    req = BillingVerifyRequest(
        purchase_token="tok_1",
        product_id="2000_credits",
        package_name="com.other.app",
    )

    with pytest.raises(HTTPException) as exc_info:
        await service.verify_and_award_credits(user_id=2, request=req)

    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_verify_and_award_credits_pending_purchase_rejected():
    credit_service = MagicMock()
    credit_service.get_by_idempotency_key = AsyncMock(return_value=None)
    credit_service.add_credits = AsyncMock()

    google_play_service = MagicMock()
    google_play_service.verify_product = AsyncMock(return_value={"purchaseState": 2})

    service = BillingService(
        credit_service=credit_service,
        google_play_service=google_play_service,
        settings=_make_settings(),
    )

    req = BillingVerifyRequest(
        purchase_token="tok_pending",
        product_id="2000_credits",
        package_name="com.learnitin.learnitin",
    )

    with pytest.raises(HTTPException) as exc_info:
        await service.verify_and_award_credits(user_id=2, request=req)

    assert exc_info.value.status_code == 400
    credit_service.add_credits.assert_not_called()


@pytest.mark.asyncio
async def test_billing_verify_endpoint_route():
    mock_user = SimpleNamespace(id=2, is_active=True)

    credit_service = MagicMock()
    credit_service.get_by_idempotency_key = AsyncMock(return_value=None)
    credit_service.add_credits = AsyncMock(return_value=SimpleNamespace(id=99))
    credit_service.commit_all = AsyncMock()
    credit_service.get_balance = AsyncMock(return_value=2000)

    google_play_service = GooglePlayService(_make_settings(GOOGLE_PLAY_MOCK=True))
    billing_service = BillingService(
        credit_service=credit_service,
        google_play_service=google_play_service,
        settings=_make_settings(GOOGLE_PLAY_MOCK=True),
    )

    app.dependency_overrides[get_current_active_user] = lambda: mock_user
    app.dependency_overrides[get_billing_service] = lambda: billing_service

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/billing/verify",
                json={
                    "purchase_token": "kkjmnemlmkjnnolmlmbecgdi.AO-J1OwoINRRW-YaPn8I6yzqMpqIJ10cXss4zqqIFY6vKV1nn4xm1dyUeYx4fHhA_X48S79-98ptLzO1aUTK6xuSQwHKe1j2XOkUDKtqXg9vaPUA-QqSNEs",
                    "product_id": "2000_credits",
                    "package_name": "com.learnitin.learnitin",
                },
            )
        assert response.status_code == 200
        body = response.json()
        assert body["status_code"] == 200
        assert body["data"]["verified"] is True
        assert body["data"]["credits_awarded"] == 2000
        assert body["data"]["balance"] == 2000
        assert body["data"]["transaction_id"] == 99
        assert body["data"]["product_id"] == "2000_credits"
        assert body["data"]["package_name"] == "com.learnitin.learnitin"
    finally:
        app.dependency_overrides.clear()

