"""Credit service for business logic.

Provides write operations for the credit system:
    - add_credits: Top up credits (purchase, bonus, admin grant, refund)
    - spend_credits: Debit credits with balance check and row-level locking
    - refund: Reverse a previous debit

All debit operations hard-block on insufficient balance — no negative
balances are allowed.
"""

from typing import Optional
from fastapi import HTTPException, status
from sqlalchemy import delete, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.common.cache import cache_service
from app.common.service import Commitable
from app.core.models.credit import CreditLedger, CreditTransactionType
from app.core.models.user import User

BALANCE_CACHE = "credit_balances"
LEDGER_THRESHOLD = 100
cache_service.register(BALANCE_CACHE, maxsize=4096, ttl=30)


async def get_cached_credit_balance(
    session: AsyncSession, user_id: int, *, use_cache: bool = True
) -> int:
    """Get the current credit balance for a user with a 30-second TTL cache."""
    if use_cache:
        cached = cache_service.get(BALANCE_CACHE, user_id)
        if cached is not None:
            return cached

    result = await session.execute(
        select(func.coalesce(func.sum(CreditLedger.amount), 0)).where(
            col(CreditLedger.user_id) == user_id
        )
    )
    balance: int = result.scalar_one()
    cache_service.set(BALANCE_CACHE, user_id, balance)
    return balance


class InsufficientCreditsError(HTTPException):
    """Raised when a user tries to spend more credits than they have."""

    def __init__(self, balance: int, required: int):
        super().__init__(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "error": "insufficient_credits",
                "balance": balance,
                "required": required,
                "message": f"Insufficient credits. You have {balance} credits but need {required}.",
            },
        )


class DuplicateTransactionError(HTTPException):
    """Raised when a transaction with the same idempotency key already exists."""

    def __init__(self, idempotency_key: str):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "duplicate_transaction",
                "idempotency_key": idempotency_key,
                "message": "This transaction has already been processed.",
            },
        )


class CreditService(Commitable):
    """Service for credit write operations and balance integrity."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def get_balance(self, user_id: int) -> int:
        """Get current credit balance for a user (used by credit guards/services)."""
        return await get_cached_credit_balance(self.session, user_id)

    async def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> Optional[CreditLedger]:
        """Look up an existing ledger entry by its idempotency key."""
        return await self._get_by_idempotency_key(idempotency_key)

    async def _get_by_idempotency_key(
        self, idempotency_key: str
    ) -> Optional[CreditLedger]:
        result = await self.session.execute(
            select(CreditLedger).where(
                col(CreditLedger.idempotency_key) == idempotency_key
            )
        )
        return result.scalar_one_or_none()

    async def _get_balance_for_update(self, user_id: int) -> int:
        # Lock the user row to serialize concurrent debits without using FOR UPDATE on an aggregate
        await self.session.execute(
            select(User.id).where(col(User.id) == user_id).with_for_update()
        )
        result = await self.session.execute(
            select(func.coalesce(func.sum(CreditLedger.amount), 0)).where(
                col(CreditLedger.user_id) == user_id
            )
        )
        return result.scalar_one()

    async def _create_entry(self, entry: CreditLedger) -> CreditLedger:
        self.session.add(entry)
        await self.session.flush()
        await self.session.refresh(entry)
        cache_service.delete(BALANCE_CACHE, entry.user_id)
        return entry

    # ==================== Credits (positive) ====================

    async def add_credits(
        self,
        user_id: int,
        amount: int,
        transaction_type: CreditTransactionType,
        description: str,
        *,
        reference_id: Optional[str] = None,
        reference_type: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> CreditLedger:
        """Add credits to a user's balance."""
        if amount <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Credit amount must be positive.",
            )

        if idempotency_key:
            existing = await self._get_by_idempotency_key(idempotency_key)
            if existing:
                raise DuplicateTransactionError(idempotency_key)

        entry = CreditLedger(
            user_id=user_id,
            amount=amount,
            transaction_type=transaction_type,
            description=description,
            reference_id=reference_id,
            reference_type=reference_type,
            idempotency_key=idempotency_key,
        )

        try:
            return await self._create_entry(entry)
        except IntegrityError:
            await self.session.rollback()
            raise DuplicateTransactionError(idempotency_key or "unknown")

    # ==================== Debits (negative) ====================

    async def spend_credits(
        self,
        user_id: int,
        amount: int,
        transaction_type: CreditTransactionType,
        description: str,
        *,
        reference_id: Optional[str] = None,
        reference_type: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Optional[CreditLedger]:
        """Spend credits for an action. Hard-blocks on insufficient balance."""
        amount = abs(amount)
        if amount == 0:
            return None
        if amount < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debit amount must be positive.",
            )

        if idempotency_key:
            existing = await self._get_by_idempotency_key(idempotency_key)
            if existing:
                raise DuplicateTransactionError(idempotency_key)

        balance = await self._get_balance_for_update(user_id)
        if balance < amount:
            raise InsufficientCreditsError(balance=balance, required=amount)

        entry = CreditLedger(
            user_id=user_id,
            amount=-amount,
            transaction_type=transaction_type,
            description=description,
            reference_id=reference_id,
            reference_type=reference_type,
            idempotency_key=idempotency_key,
        )

        try:
            await self.prune_ledger(user_id)
            return await self._create_entry(entry)
        except IntegrityError:
            await self.session.rollback()
            raise DuplicateTransactionError(idempotency_key or "unknown")

    # ==================== Refund ====================

    async def refund(
        self,
        user_id: int,
        original_idempotency_key: str,
        description: str,
    ) -> CreditLedger:
        """Reverse a previous debit by inserting a positive refund entry."""
        original = await self._get_by_idempotency_key(original_idempotency_key)
        if not original:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Original transaction not found.",
            )

        if original.amount >= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Can only refund debit transactions (negative amount).",
            )

        refund_key = f"refund_{original_idempotency_key}"
        return await self.add_credits(
            user_id=user_id,
            amount=abs(original.amount),
            transaction_type=CreditTransactionType.REFUND,
            description=description,
            reference_id=original.reference_id,
            reference_type=original.reference_type,
            idempotency_key=refund_key,
        )

    # ==================== Ledger Pruning ====================

    async def prune_ledger(
        self,
        user_id: int,
        threshold: int = LEDGER_THRESHOLD,
    ) -> Optional[CreditLedger]:
        """Consolidate a user's ledger into a single balance entry if it exceeds threshold.

        Atomically locks the user row, checks entry count against ``threshold``,
        sums the current balance, deletes all existing ledger rows for the user,
        and inserts a single summary row with the calculated balance.
        """
        tx_ctx = (
            self.session.begin_nested()
            if self.session.in_transaction()
            else self.session.begin()
        )
        async with tx_ctx:
            await self.session.execute(
                select(User.id).where(col(User.id) == user_id).with_for_update()
            )

            count_result = await self.session.execute(
                select(func.count())
                .select_from(CreditLedger)
                .where(col(CreditLedger.user_id) == user_id)
            )
            entry_count: int = count_result.scalar_one()
            if entry_count <= threshold:
                return None

            balance_result = await self.session.execute(
                select(func.coalesce(func.sum(CreditLedger.amount), 0)).where(
                    col(CreditLedger.user_id) == user_id
                )
            )
            balance: int = balance_result.scalar_one()

            await self.session.execute(
                delete(CreditLedger).where(col(CreditLedger.user_id) == user_id)
            )

            consolidated = CreditLedger(
                user_id=user_id,
                amount=balance,
                transaction_type=CreditTransactionType.ADMIN_GRANT,
                description=f"Ledger pruned ({entry_count} entries consolidated)",
                reference_type="ledger_prune",
            )
            self.session.add(consolidated)
            await self.session.flush()
            await self.session.refresh(consolidated)

        cache_service.delete(BALANCE_CACHE, user_id)
        return consolidated
