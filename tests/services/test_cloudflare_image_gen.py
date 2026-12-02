"""Unit tests for CloudFlareImageGen service."""

import base64
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.common.config import Settings
from app.services.cloudflare_image_gen import CloudFlareImageGen


def _make_settings(**overrides) -> Settings:
    defaults = {
        "SECRET_KEY": "test-secret",
        "CLOUDFLARE_ACCOUNT_ID": "test-account-id",
        "CLOUDFLARE_API_TOKEN": "test-api-token",
        "CLOUDFLARE_IMAGE_MODEL": "@cf/black-forest-labs/flux-1-schnell",
        "CLOUDFLARE_IMAGE_STEPS": 4,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.mark.asyncio
async def test_generate_image_base64_success():
    """Should call Cloudflare Workers AI with 4 steps and decode base64 image."""
    raw_bytes = b"fake-jpeg-bytes"
    encoded = base64.b64encode(raw_bytes).decode("utf-8")

    mock_response = MagicMock()
    mock_response.headers = {"content-type": "application/json"}
    mock_response.json.return_value = {"success": True, "result": {"image": encoded}}
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    service = CloudFlareImageGen(_make_settings())

    with patch("app.services.cloudflare_image_gen.httpx.AsyncClient", return_value=mock_client):
        result = await service.generate_image("A minimal illustration of Python")

    assert result == raw_bytes
    mock_client.post.assert_awaited_once()
    call_args = mock_client.post.call_args
    assert call_args.args[0] == (
        "https://api.cloudflare.com/client/v4/accounts/test-account-id/ai/run/@cf/black-forest-labs/flux-1-schnell"
    )
    assert call_args.kwargs["json"] == {
        "prompt": "A minimal illustration of Python",
        "steps": 4,
    }


@pytest.mark.asyncio
async def test_generate_image_binary_response():
    """Should return raw bytes directly when Cloudflare responds with image/* content-type."""
    raw_bytes = b"\x89PNG\r\n\x1a\n"

    mock_response = MagicMock()
    mock_response.headers = {"content-type": "image/png"}
    mock_response.content = raw_bytes
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    service = CloudFlareImageGen(_make_settings())

    with patch("app.services.cloudflare_image_gen.httpx.AsyncClient", return_value=mock_client):
        result = await service.generate_image("A futuristic library")

    assert result == raw_bytes


@pytest.mark.asyncio
async def test_generate_image_missing_credentials():
    """Should raise ValueError when account ID or API token is missing."""
    service = CloudFlareImageGen(_make_settings(CLOUDFLARE_ACCOUNT_ID="", CLOUDFLARE_API_TOKEN=""))

    with pytest.raises(ValueError, match="CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN"):
        await service.generate_image("test prompt")


@pytest.mark.asyncio
async def test_generate_image_api_failure_returns_none():
    """Should return None when Cloudflare API returns an error."""
    mock_response = MagicMock()
    mock_response.headers = {"content-type": "application/json"}
    mock_response.json.return_value = {"success": False, "errors": [{"message": "rate limited"}]}
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    service = CloudFlareImageGen(_make_settings())

    with patch("app.services.cloudflare_image_gen.httpx.AsyncClient", return_value=mock_client):
        result = await service.generate_image("test prompt")

    assert result is None

