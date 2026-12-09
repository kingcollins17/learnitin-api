"""Billing request and response schemas."""

from typing import Optional
from pydantic import BaseModel, Field


class BillingVerifyRequest(BaseModel):
    """Request schema for verifying a Google Play in-app credit purchase."""

    purchase_token: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Google Play purchase token (also used as idempotency key)",
    )
    product_id: str = Field(
        ...,
        min_length=1,
        description="Google Play product ID (e.g. '2000_credits')",
    )
    package_name: Optional[str] = Field(
        default=None,
        description="Android application package name (e.g. 'com.learnitin.learnitin')",
    )


class BillingVerifyResponse(BaseModel):
    """Response schema for a verified credit purchase."""

    verified: bool = Field(default=True, description="Whether the purchase was verified")
    product_id: str = Field(description="Verified Google Play product ID")
    package_name: str = Field(description="Verified Android package name")
    credits_awarded: int = Field(description="Number of credits awarded to the user")
    balance: int = Field(description="User's updated credit balance")
    transaction_id: int = Field(description="Credit ledger entry ID")
    order_id: Optional[str] = Field(default=None, description="Google Play order ID, if available")

