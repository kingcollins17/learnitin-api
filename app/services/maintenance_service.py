"""Service for database maintenance and cleanup tasks."""

import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.common.service import Commitable
from app.core.models.course import Course
from app.core.models.lesson import LessonAudio
from app.services.storage_service import StorageService

logger = logging.getLogger(__name__)


class DBMaintenanceService(Commitable):
    """Service for cross-feature database maintenance operations."""

    def __init__(
        self,
        session: AsyncSession,
        storage_service: StorageService,
    ):
        self.session = session
        self.storage_service = storage_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def _cleanup_orphans(
        self, records: list, url_attr: str, label: str
    ) -> dict:
        if not records:
            logger.info(f"No orphaned {label} found.")
            return {"deleted_count": 0, "storage_deleted": 0}

        logger.info(f"Found {len(records)} orphaned {label}.")
        deleted_from_storage = 0
        deleted_from_db = 0

        for record in records:
            url = getattr(record, url_attr, None)
            if url:
                if self.storage_service.delete_file(url):
                    deleted_from_storage += 1
                else:
                    logger.warning(f"Failed to delete {label} file from storage: {url}")

            await self.session.delete(record)
            deleted_from_db += 1

        await self.session.commit()
        results = {
            "orphans_found": len(records),
            "storage_deleted": deleted_from_storage,
            "db_deleted": deleted_from_db,
        }
        logger.info(f"{label.capitalize()} cleanup completed: {results}")
        return results

    async def cleanup_orphaned_audios(self) -> dict:
        """Identify and delete LessonAudio records no longer linked to a lesson."""
        logger.info("Starting orphaned audios cleanup...")
        result = await self.session.execute(
            select(LessonAudio).where(col(LessonAudio.lesson_id).is_(None))
        )
        return await self._cleanup_orphans(
            list(result.scalars().all()), "audio_url", "audios"
        )

    async def cleanup_orphaned_courses(self) -> dict:
        """Identify and delete Course records with no creator and not public."""
        logger.info("Starting orphaned courses cleanup...")
        result = await self.session.execute(
            select(Course).where(
                col(Course.user_id).is_(None),
                col(Course.is_public) == False,  # noqa: E712
            )
        )
        return await self._cleanup_orphans(
            list(result.scalars().all()), "image_url", "courses"
        )

    async def run_all_maintenance(self) -> dict:
        """Run all identified maintenance tasks."""
        logger.info("Running all database maintenance tasks...")
        results = {}

        try:
            results["audios"] = await self.cleanup_orphaned_audios()
        except Exception as e:
            logger.error(f"Audio cleanup error: {e}", exc_info=True)
            results["audios"] = {"error": str(e)}

        try:
            results["courses"] = await self.cleanup_orphaned_courses()
        except Exception as e:
            logger.error(f"Course cleanup error: {e}", exc_info=True)
            results["courses"] = {"error": str(e)}

        logger.info("Database maintenance tasks completed.")
        return results
