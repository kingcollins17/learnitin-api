"""Tests for CreditService.prune_ledger."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.models.credit import CreditLedger, CreditTransactionType
from app.features.credits.credit_service import (
    BALANCE_CACHE,
    LEDGER_THRESHOLD,
    CreditService,
)
from app.common.cache import cache_service


def _make_async_tx_cm(events: list[str], name: str):
    cm = MagicMock()

    async def _aenter():
        events.append(f"enter:{name}")
        return cm

    async def _aexit(exc_type, exc, tb):
        if exc_type is not None:
            events.append(f"rollback:{name}")
            return False
        events.append(f"commit:{name}")
        return False

    cm.__aenter__ = AsyncMock(side_effect=_aenter)
    cm.__aexit__ = AsyncMock(side_effect=_aexit)
    return cm


def _scalar_result(value):
    res = MagicMock()
    res.scalar_one.return_value = value
    return res


@pytest.mark.asyncio
async def test_prune_ledger_noop_when_below_threshold():
    events: list[str] = []
    session = MagicMock()
    session.in_transaction.return_value = False
    session.begin.return_value = _make_async_tx_cm(events, "tx")
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # user FOR UPDATE lock
            _scalar_result(LEDGER_THRESHOLD),  # count == 100 (not exceeded)
        ]
    )

    service = CreditService(session)
    result = await service.prune_ledger(user_id=7)

    assert result is None
    assert session.execute.await_count == 2
    session.add.assert_not_called()
    assert events == ["enter:tx", "commit:tx"]


@pytest.mark.asyncio
async def test_prune_ledger_consolidates_when_exceeding_threshold():
    events: list[str] = []
    session = MagicMock()
    session.in_transaction.return_value = True
    session.begin_nested.return_value = _make_async_tx_cm(events, "nested")
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # user FOR UPDATE lock
            _scalar_result(105),  # count > 100
            _scalar_result(2450),  # sum(amount)
            MagicMock(),  # delete
        ]
    )
    session.flush = AsyncMock()
    session.refresh = AsyncMock()

    cache_service.set(BALANCE_CACHE, 7, 999)

    service = CreditService(session)
    result = await service.prune_ledger(user_id=7)

    assert isinstance(result, CreditLedger)
    assert result.user_id == 7
    assert result.amount == 2450
    assert result.transaction_type == CreditTransactionType.ADMIN_GRANT
    assert result.reference_type == "ledger_prune"
    assert "105" in (result.description or "")
    session.add.assert_called_once_with(result)
    session.flush.assert_awaited_once()
    session.refresh.assert_awaited_once_with(result)
    assert cache_service.get(BALANCE_CACHE, 7) is None
    assert events == ["enter:nested", "commit:nested"]


@pytest.mark.asyncio
async def test_prune_ledger_rolls_back_atomically_on_failure():
    events: list[str] = []
    session = MagicMock()
    session.in_transaction.return_value = False
    session.begin.return_value = _make_async_tx_cm(events, "tx")
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # user FOR UPDATE lock
            _scalar_result(150),  # count > 100
            _scalar_result(500),  # sum(amount)
            MagicMock(),  # delete
        ]
    )
    session.flush = AsyncMock(side_effect=RuntimeError("db failure"))

    cache_service.set(BALANCE_CACHE, 9, 500)

    service = CreditService(session)
    with pytest.raises(RuntimeError, match="db failure"):
        await service.prune_ledger(user_id=9)

    assert events == ["enter:tx", "rollback:tx"]
    assert cache_service.get(BALANCE_CACHE, 9) == 500


@pytest.mark.asyncio
async def test_spend_credits_calls_prune_ledger():
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # _get_balance_for_update: user FOR UPDATE lock
            _scalar_result(500),  # _get_balance_for_update: balance == 500
        ]
    )
    session.flush = AsyncMock()
    session.refresh = AsyncMock()

    service = CreditService(session)
    service.prune_ledger = AsyncMock(return_value=None)  # type: ignore[method-assign]

    entry = await service.spend_credits(
        user_id=7,
        amount=10,
        transaction_type=CreditTransactionType.COURSE_GENERATION,
        description="Generated course",
    )

    service.prune_ledger.assert_awaited_once_with(7)
    assert entry is not None
    assert entry.amount == -10
    session.add.assert_called_once_with(entry)

