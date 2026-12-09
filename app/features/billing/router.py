"""Billing API endpoints for in-app purchase verification."""

import traceback
from fastapi import APIRouter, Depends, HTTPException, status

from app.common.dependencies import get_billing_service
from app.common.deps import get_current_active_user
from app.common.events import LogEvent, LogLevel, event_bus
from app.common.responses import ApiResponse, success_response
from app.core.models.user import User
from .billing_service import BillingService
from .schemas import BillingVerifyRequest, BillingVerifyResponse

router = APIRouter()


@router.post("/verify", response_model=ApiResponse[BillingVerifyResponse])
async def verify_purchase(
    request: BillingVerifyRequest,
    current_user: User = Depends(get_current_active_user),
    billing_service: BillingService = Depends(get_billing_service),
):
    """Verify a Google Play credit purchase and award credits to the user."""
    try:
        result = await billing_service.verify_and_award_credits(
            user_id=current_user.id,  # type: ignore[arg-type]
            request=request,
        )
        # await event_bus.dispatch(
        #     LogEvent(
        #         level=LogLevel.INFO,
        #         message=(
        #             f"User {current_user.id} verified purchase {request.product_id} "
        #             f"and received {result.credits_awarded} credits"
        #         ),
        #         data={
        #             "user_id": current_user.id,
        #             "product_id": request.product_id,
        #             "credits_awarded": result.credits_awarded,
        #             "transaction_id": result.transaction_id,
        #             "order_id": result.order_id,
        #         },
        #     )
        # )
        return success_response(
            data=result,
            details=f"Purchase verified and {result.credits_awarded} credits awarded.",
        )
    except HTTPException:
        raise
    except Exception as e:
        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=f"Failed to verify purchase for user {current_user.id}",
                data={
                    "user_id": current_user.id,
                    "product_id": request.product_id,
                    "error": str(e),
                    "stacktrace": traceback.format_exc(),
                },
            )
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to verify purchase. Please try again later.",
        )

