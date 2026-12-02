"""Service for generating images using Cloudflare Workers AI."""

import base64
import logging
from typing import Optional

import httpx

from app.common.config import Settings

logger = logging.getLogger(__name__)


class CloudFlareImageGen:
    """Service for generating images via Cloudflare Workers AI (cost-effective 4-step FLUX.1 schnell)."""

    DEFAULT_MODEL = "@cf/black-forest-labs/flux-1-schnell"
    DEFAULT_STEPS = 4
    BASE_URL = "https://api.cloudflare.com/client/v4/accounts"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.account_id = settings.CLOUDFLARE_ACCOUNT_ID
        self.api_token = settings.CLOUDFLARE_API_TOKEN
        self.model = settings.CLOUDFLARE_IMAGE_MODEL or self.DEFAULT_MODEL
        self.steps = max(1, min(settings.CLOUDFLARE_IMAGE_STEPS or self.DEFAULT_STEPS, 8))

        if not self.account_id or not self.api_token:
            logger.warning("CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN is not set")

    async def generate_image(self, prompt: str) -> Optional[bytes]:
        """
        Generate an image from the given text prompt using Cloudflare Workers AI.

        Args:
            prompt: The text prompt for image generation.

        Returns:
            The generated image data as bytes, or None if generation fails.
        """
        if not self.account_id or not self.api_token:
            raise ValueError("CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN must be set")

        url = f"{self.BASE_URL}/{self.account_id}/ai/run/{self.model}"
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "prompt": prompt[:2048],
            "steps": self.steps,
        }

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                response = await client.post(url, headers=headers, json=payload)
                response.raise_for_status()

            content_type = response.headers.get("content-type", "")
            if content_type.startswith("image/"):
                return response.content

            data = response.json()
            if not data.get("success", True):
                logger.error("Cloudflare Workers AI error: %s", data.get("errors"))
                return None

            image_b64 = (data.get("result") or {}).get("image")
            if not image_b64:
                logger.error("Cloudflare Workers AI response missing result.image")
                return None

            return base64.b64decode(image_b64)
        except Exception as exc:
            logger.error("Error generating image with Cloudflare Workers AI: %s", exc)
            return None

