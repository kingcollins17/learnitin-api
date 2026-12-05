"""App Configurations service layer."""

from datetime import datetime, timezone
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.common.service import Commitable
from app.core.models.app_config import AppConfig


class AppConfigService(Commitable):
    """Service for AppConfig write operations and business logic."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit active database session."""
        await self.session.commit()

    async def create_config(self, config_data: dict) -> AppConfig:
        """Create a new configuration."""
        key = config_data.get("key")
        if not key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Configuration key is required",
            )

        existing = (
            await self.session.execute(select(AppConfig).where(AppConfig.key == key))
        ).scalar_one_or_none()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Configuration with key '{key}' already exists",
            )

        config = AppConfig(
            key=key,
            value=config_data.get("value"),
            metadata_json=config_data.get("metadata_json"),
        )
        self.session.add(config)
        await self.session.flush()
        await self.session.refresh(config)
        return config

    async def update_config(self, config_id: int, update_data: dict) -> AppConfig:
        """Update an existing configuration."""
        config = await self.session.get(AppConfig, config_id)
        if not config:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration not found",
            )

        new_key = update_data.get("key")
        if new_key and new_key != config.key:
            existing = (
                await self.session.execute(
                    select(AppConfig).where(AppConfig.key == new_key)
                )
            ).scalar_one_or_none()
            if existing:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Configuration with key '{new_key}' already exists",
                )
            config.key = new_key

        if "value" in update_data and update_data["value"] is not None:
            config.value = update_data["value"]

        if "metadata_json" in update_data:
            config.metadata_json = update_data["metadata_json"]

        config.updated_at = datetime.now(timezone.utc)
        self.session.add(config)
        await self.session.flush()
        await self.session.refresh(config)
        return config

    async def delete_config(self, config_id: int) -> None:
        """Delete a configuration."""
        config = await self.session.get(AppConfig, config_id)
        if not config:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration not found",
            )

        await self.session.delete(config)
        await self.session.flush()
