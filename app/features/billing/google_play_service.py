"""Google Play Developer API service for verifying in-app purchases."""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException, status
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.common.config import Settings

logger = logging.getLogger(__name__)


class GooglePlayService:
    """Service for verifying one-time product purchases with Google Play Developer API."""

    SCOPES = ["https://www.googleapis.com/auth/androidpublisher"]

    def __init__(self, settings: Settings):
        self.settings = settings
        self.package_name = settings.GOOGLE_PLAY_PACKAGE_NAME
        self._service: Any = None

    def _load_credentials_info(self) -> dict[str, Any]:
        """Load service account JSON from GOOGLE_PLAY_CREDENTIALS_JSON or FIREBASE_CREDENTIALS_JSON."""
        raw = (
            getattr(self.settings, "GOOGLE_PLAY_CREDENTIALS_JSON", "")
            or self.settings.FIREBASE_CREDENTIALS_JSON
        )
        if not raw:
            raise ValueError(
                "Google Play credentials are not configured "
                "(set GOOGLE_PLAY_CREDENTIALS_JSON or FIREBASE_CREDENTIALS_JSON)."
            )

        if os.path.exists(raw):
            with open(raw, "r", encoding="utf-8") as f:
                info = json.load(f)
        else:
            info = json.loads(raw)

        if "private_key" in info and isinstance(info["private_key"], str):
            info["private_key"] = info["private_key"].replace("\\n", "\n")

        return info

    def _get_service(self) -> Any:
        """Lazily initialize and return the Google Play androidpublisher v3 client."""
        if self._service is None:
            try:
                info = self._load_credentials_info()
                credentials = service_account.Credentials.from_service_account_info(
                    info, scopes=self.SCOPES
                )
                self._service = build(
                    "androidpublisher",
                    "v3",
                    credentials=credentials,
                    cache_discovery=False,
                )
            except Exception as e:
                logger.error("Failed to initialize Google Play service: %s", e)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Google Play billing verification service is unavailable.",
                )
        return self._service

    async def verify_product(
        self,
        product_id: str,
        purchase_token: str,
        package_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Verify a one-time product purchase with Google Play.

        Args:
            product_id: Google Play SKU / product ID (e.g. '2000_credits').
            purchase_token: Token returned by Google Play Billing Library.
            package_name: Optional override; defaults to settings.GOOGLE_PLAY_PACKAGE_NAME.

        Returns:
            Google Play ProductPurchase resource dict.
        """
        pkg = package_name or self.package_name

        if self.settings.GOOGLE_PLAY_MOCK:
            logger.info("MOCK MODE: Verifying Google Play product %s", product_id)
            return {
                "kind": "androidpublisher#productPurchase",
                "purchaseTimeMillis": str(int(datetime.now(timezone.utc).timestamp() * 1000)),
                "purchaseState": 0,  # 0 = Purchased
                "consumptionState": 0,
                "acknowledgementState": 1,
                "orderId": f"GPA.MOCK-{purchase_token[:12]}",
            }

        service = self._get_service()

        def _execute_get() -> dict[str, Any]:
            return (
                service.purchases()
                .products()
                .get(
                    packageName=pkg,
                    productId=product_id,
                    token=purchase_token,
                )
                .execute()
            )

        try:
            return await asyncio.to_thread(_execute_get)
        except HttpError as e:
            http_status = getattr(e.resp, "status", None)
            logger.warning(
                "Google Play API error (status=%s) for product=%s: %s",
                http_status,
                product_id,
                e,
            )
            if http_status in (400, 404, 410):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid or expired Google Play purchase token.",
                )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to verify purchase with Google Play.",
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Unexpected Google Play verification error: %s", e)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to verify purchase with Google Play.",
            )

    async def acknowledge_product(
        self,
        product_id: str,
        purchase_token: str,
        package_name: Optional[str] = None,
    ) -> None:
        """Best-effort acknowledgement of an unacknowledged Google Play product purchase."""
        if self.settings.GOOGLE_PLAY_MOCK:
            return

        pkg = package_name or self.package_name
        service = self._get_service()

        def _execute_ack() -> None:
            service.purchases().products().acknowledge(
                packageName=pkg,
                productId=product_id,
                token=purchase_token,
                body={},
            ).execute()

        try:
            await asyncio.to_thread(_execute_ack)
        except Exception as e:
            logger.warning(
                "Non-fatal: failed to acknowledge Google Play product %s: %s",
                product_id,
                e,
            )

