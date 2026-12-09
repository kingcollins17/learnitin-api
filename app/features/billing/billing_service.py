"""Billing service for verifying credit purchases and awarding credits."""

import re
from fastapi import HTTPException, status

from app.common.config import Settings
from app.core.models.credit import CreditTransactionType
from app.features.credits.credit_service import CreditService, DuplicateTransactionError
from .google_play_service import GooglePlayService
from .schemas import BillingVerifyRequest, BillingVerifyResponse

CREDIT_PRODUCT_PACKS: dict[str, int] = {
    "100_credits": 100,
    "250_credits": 250,
    "500_credits": 500,
    "1000_credits": 1000,
    "2000_credits": 2000,
    "5000_credits": 5000,
    "10000_credits": 10000,
}

_PRODUCT_PATTERNS = (
    re.compile(r"^(\d+)_credits$"),
    re.compile(r"^credits_(\d+)$"),
)


def resolve_credits_for_product(product_id: str) -> int:
    """Resolve the number of credits for a Google Play product ID.

    Checks the known product catalog first, then falls back to '<amount>_credits'
    or 'credits_<amount>' naming conventions.
    """
    if product_id in CREDIT_PRODUCT_PACKS:
        return CREDIT_PRODUCT_PACKS[product_id]

    for pattern in _PRODUCT_PATTERNS:
        match = pattern.match(product_id.strip())
        if match:
            amount = int(match.group(1))
            if amount > 0:
                return amount

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown or unsupported credit product: '{product_id}'.",
    )


class BillingService:
    """Orchestrates purchase verification and atomic credit awarding."""

    def __init__(
        self,
        credit_service: CreditService,
        google_play_service: GooglePlayService,
        settings: Settings,
    ):
        self.credit_service = credit_service
        self.google_play_service = google_play_service
        self.settings = settings

    async def verify_and_award_credits(
        self, user_id: int, request: BillingVerifyRequest
    ) -> BillingVerifyResponse:
        """Verify a Google Play purchase and award the corresponding credits."""
        package_name = request.package_name or self.settings.GOOGLE_PLAY_PACKAGE_NAME
        if (
            self.settings.GOOGLE_PLAY_PACKAGE_NAME
            and package_name != self.settings.GOOGLE_PLAY_PACKAGE_NAME
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Invalid package_name '{package_name}'. "
                    f"Expected '{self.settings.GOOGLE_PLAY_PACKAGE_NAME}'."
                ),
            )

        credits_amount = resolve_credits_for_product(request.product_id)

        # Reject duplicate purchase tokens before calling Google Play API
        existing = await self.credit_service.get_by_idempotency_key(
            request.purchase_token
        )
        if existing is not None:
            raise DuplicateTransactionError(request.purchase_token)

        purchase_data = await self.google_play_service.verify_product(
            product_id=request.product_id,
            purchase_token=request.purchase_token,
            package_name=package_name,
        )

        # Google Play ProductPurchase.purchaseState: 0 = Purchased, 1 = Canceled, 2 = Pending
        purchase_state = purchase_data.get("purchaseState")
        if purchase_state != 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Purchase is not completed (purchaseState={purchase_state}).",
            )

        order_id = purchase_data.get("orderId")
        entry = await self.credit_service.add_credits(
            user_id=user_id,
            amount=credits_amount,
            transaction_type=CreditTransactionType.PURCHASE,
            description=f"Purchased {credits_amount} credits ({request.product_id})",
            reference_id=order_id or request.product_id,
            reference_type="google_play_purchase",
            idempotency_key=request.purchase_token,
        )
        await self.credit_service.commit_all()

        if purchase_data.get("acknowledgementState") == 0:
            await self.google_play_service.acknowledge_product(
                product_id=request.product_id,
                purchase_token=request.purchase_token,
                package_name=package_name,
            )

        balance = await self.credit_service.get_balance(user_id)

        return BillingVerifyResponse(
            verified=True,
            product_id=request.product_id,
            package_name=package_name,
            credits_awarded=credits_amount,
            balance=balance,
            transaction_id=entry.id,  # type: ignore[arg-type]
            order_id=order_id,
        )

