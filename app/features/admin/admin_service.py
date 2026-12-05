"""Admin business logic and service layer."""

import logging
import math
from datetime import datetime, timezone, timedelta
from typing import Optional, List

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, col

from app.common.service import Commitable
from app.common.events import event_bus, NotificationInAppPushEvent, NotificationMulticastPushEvent
from app.core.models.user import User
from app.features.users.services.user_service import UserService
from app.features.users.schemas import UserResponse
from app.core.models import Course
from app.core.models.lesson import Lesson, LessonAudio
from app.core.notifications.notification_service import NotificationService
from app.core.notifications.schemas import NotificationCreate
from app.core.models.notification import NotificationType
from app.services.storage_service import StorageService
from app.services.maintenance_service import DBMaintenanceService
from app.features.admin.schemas import AdminUserListResponse, AdminStatsResponse

logger = logging.getLogger(__name__)


class AdminService(Commitable):
    """Service for admin-level business logic.

    Orchestrates cross-feature operations using existing repositories and services.
    """

    def __init__(
        self,
        session: AsyncSession,
        user_service: UserService,
        notification_service: NotificationService,
        storage_service: StorageService,
        maintenance_service: DBMaintenanceService,
    ):
        self.session = session
        self.user_service = user_service
        self.notification_service = notification_service
        self.storage_service = storage_service
        self.maintenance_service = maintenance_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    # ========== User Management ==========

    async def list_users(
        self,
        page: int = 1,
        per_page: int = 20,
        search: Optional[str] = None,
        is_active: Optional[bool] = None,
        is_superuser: Optional[bool] = None,
        created_after: Optional[datetime] = None,
        created_before: Optional[datetime] = None,
    ) -> AdminUserListResponse:
        """List all users with pagination and multi-dimensional filtering.

        Args:
            page: Page number (1-indexed).
            per_page: Number of items per page.
            search: Optional search query for email, username, or full_name.
            is_active: Filter by active status.
            is_superuser: Filter by superuser status.
            created_after: Filter users created after this datetime.
            created_before: Filter users created before this datetime.

        Returns:
            Paginated user list with metadata.
        """
        session = self.session

        # Build base query
        query = select(User)
        count_query = select(func.count()).select_from(User)

        # Text search across email, username, and full_name
        if search:
            search_filter = (
                col(User.email).contains(search)
                | col(User.username).contains(search)
                | col(User.full_name).contains(search)
            )
            query = query.where(search_filter)
            count_query = count_query.where(search_filter)

        # Dimensional filters
        if is_active is not None:
            query = query.where(col(User.is_active) == is_active)
            count_query = count_query.where(col(User.is_active) == is_active)

        if is_superuser is not None:
            query = query.where(col(User.is_superuser) == is_superuser)
            count_query = count_query.where(col(User.is_superuser) == is_superuser)

        if created_after is not None:
            query = query.where(col(User.created_at) >= created_after)
            count_query = count_query.where(col(User.created_at) >= created_after)

        if created_before is not None:
            query = query.where(col(User.created_at) <= created_before)
            count_query = count_query.where(col(User.created_at) <= created_before)

        # Get total count
        total_result = await session.execute(count_query)
        total = total_result.scalar_one()

        # Apply pagination
        skip = (page - 1) * per_page
        query = query.order_by(col(User.id).desc()).offset(skip).limit(per_page)

        result = await session.execute(query)
        users = list(result.scalars().all())

        total_pages = math.ceil(total / per_page) if per_page > 0 else 0

        return AdminUserListResponse(
            items=users,
            total=total,
            page=page,
            per_page=per_page,
            total_pages=total_pages,
        )

    async def _get_user_entity(self, user_id: int) -> User:
        """Internal helper to get a User SQLModel entity.

        Args:
            user_id: ID of the user to fetch.

        Returns:
            User entity.

        Raises:
            HTTPException: 404 if user not found.
        """
        user = await self.session.get(User, user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found",
            )
        return user

    async def get_user(self, user_id: int) -> UserResponse:
        """Get a single user by ID with detailed subscription and usage info.

        Returns:
            UserResponse with subscription and usage data populated.
        """
        user = await self._get_user_entity(user_id)

        # Map to UserResponse Pydantic model
        user_response = UserResponse.model_validate(user)

        return user_response

    async def ban_user(self, user_id: int, reason: Optional[str] = None) -> User:
        """Ban a user by setting is_active to False.

        Args:
            user_id: The user to ban.
            reason: Optional reason for the ban.

        Raises:
            HTTPException: 404 if user not found, 400 if already banned.
        """
        user = await self._get_user_entity(user_id)

        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is already inactive/banned",
            )

        if user.is_superuser:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot ban an admin user",
            )

        user.is_active = False
        user.updated_at = datetime.now(timezone.utc)
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        updated_user = user

        # Notify user about ban via notification service (persists to DB)
        ban_message = "Your account has been suspended."
        if reason:
            ban_message += f" Reason: {reason}"

        await self.notification_service.create_notification(
            NotificationCreate(
                user_id=user_id,
                title="Account Suspended",
                message=ban_message,
                type=NotificationType.SYSTEM,
            )
        )

        logger.info(f"Admin banned user {user_id}. Reason: {reason or 'N/A'}")
        return updated_user

    async def unban_user(self, user_id: int) -> User:
        """Unban a user by setting is_active to True.

        Raises:
            HTTPException: 404 if user not found, 400 if already active.
        """
        user = await self._get_user_entity(user_id)

        if user.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is already active",
            )

        user.is_active = True
        user.updated_at = datetime.now(timezone.utc)
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        updated_user = user

        # Notify user about unban
        await self.notification_service.create_notification(
            NotificationCreate(
                user_id=user_id,
                title="Account Restored",
                message="Your account has been reactivated. Welcome back!",
                type=NotificationType.SYSTEM,
            )
        )

        logger.info(f"Admin unbanned user {user_id}")
        return updated_user


    # ========== Course Management ==========

    async def list_courses(
        self,
        page: int = 1,
        per_page: int = 20,
        creator_id: Optional[int] = None,
    ) -> dict:
        """List all courses with pagination and optional filters.

        Args:
            page: Page number.
            per_page: Items per page.
            creator_id: Filter by owner/creator ID.

        Returns:
            Dict with items, total, page info.
        """
        session = self.session

        # Build query
        query = select(Course)
        count_query = select(func.count()).select_from(Course)

        if creator_id is not None:
            query = query.where(col(Course.user_id) == creator_id)
            count_query = count_query.where(col(Course.user_id) == creator_id)

        # Get total count
        count_result = await session.execute(count_query)
        total = count_result.scalar_one()

        skip = (page - 1) * per_page
        query = query.order_by(col(Course.id).desc()).offset(skip).limit(per_page)

        result = await session.execute(query)
        courses = list(result.scalars().all())

        return {
            "items": courses,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": math.ceil(total / per_page) if per_page > 0 else 0,
        }

    async def delete_course(self, course_id: int) -> dict:
        """Delete a course and its associated storage files.

        Cascading deletes will handle modules, lessons, audios in the DB.
        We also attempt to clean up the course image from storage.
        """
        session = self.session
        result = await session.execute(
            select(Course).where(col(Course.id) == course_id)
        )
        course = result.scalar_one_or_none()

        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course not found",
            )

        # Clean up storage for course image
        if course.image_url:
            self.storage_service.delete_file(course.image_url)

        await self.session.delete(course)
        await self.session.flush()
        logger.info(f"Admin deleted course {course_id}: {course.title}")

        return {"message": f"Course '{course.title}' deleted successfully"}

    # ========== Audio Management ==========

    async def list_lesson_audios(
        self, lesson_id: int
    ) -> List[LessonAudio]:
        """List all audios for a given lesson."""
        result = await self.session.execute(
            select(LessonAudio)
            .where(col(LessonAudio.lesson_id) == lesson_id)
            .order_by(col(LessonAudio.order))
        )
        return list(result.scalars().all())

    async def delete_audio(self, audio_id: int) -> dict:
        """Delete a lesson audio from Firebase Storage and the database.

        Args:
            audio_id: The ID of the audio to delete.

        Returns:
            Confirmation message.
        """
        audio = await self.session.get(LessonAudio, audio_id)
        if not audio:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Audio not found",
            )

        # Delete from Firebase Storage
        if audio.audio_url:
            deleted = self.storage_service.delete_file(audio.audio_url)
            if not deleted:
                logger.warning(
                    f"Failed to delete audio file from storage: {audio.audio_url}"
                )

        await self.session.delete(audio)
        await self.session.flush()
        logger.info(f"Admin deleted audio {audio_id}: {audio.title}")

        return {"message": f"Audio '{audio.title}' deleted successfully"}

    # ========== Notification Management ==========

    async def broadcast_notification(
        self, title: str, message: str, type: NotificationType = NotificationType.INFO
    ) -> dict:
        """Broadcast a notification to all active users via FCM multicast.

        Uses NotificationMulticastPushEvent to send a single batched FCM multicast
        call instead of N individual push events.

        Args:
            title: Notification title.
            message: Notification body.
            type: Notification type.

        Returns:
            Summary of broadcast results.
        """
        session = self.session
        result = await session.execute(
            select(User.id).where(col(User.is_active) == True)
        )
        user_ids = [row[0] for row in result.all()]

        if not user_ids:
            return {
                "message": "No active users to broadcast to",
                "sent_count": 0,
            }

        # Dispatch a single multicast event for all users
        await event_bus.dispatch(
            NotificationMulticastPushEvent(
                user_ids=user_ids,
                title=title,
                message=message,
                type=type.value,
            )
        )

        logger.info(f"Admin broadcast notification to {len(user_ids)} users via multicast")
        return {
            "message": f"Notification broadcast to {len(user_ids)} active users",
            "sent_count": len(user_ids),
        }

    async def notify_user(
        self,
        user_id: int,
        title: str,
        message: str,
        type: NotificationType = NotificationType.INFO,
    ) -> dict:
        """Send a notification to a single user via bubus event bus.

        Args:
            user_id: Target user ID.
            title: Notification title.
            message: Notification body.
            type: Notification type.
        """
        # Verify user exists
        await self._get_user_entity(user_id)

        await self.notification_service.create_notification(
            NotificationCreate(
                user_id=user_id,
                title=title,
                message=message,
                type=type,
            )
        )

        logger.info(f"Admin sent notification to user {user_id}")
        return {"message": f"Notification sent to user {user_id}"}

    async def notify_users(
        self,
        user_ids: List[int],
        title: str,
        message: str,
        type: NotificationType = NotificationType.INFO,
    ) -> dict:
        """Send notifications to a list of users via FCM multicast.

        Uses NotificationMulticastPushEvent for efficient batch delivery.
        Validates user IDs first, then dispatches a single multicast event
        for all valid users.

        Args:
            user_ids: List of target user IDs.
            title: Notification title.
            message: Notification body.
            type: Notification type.
        """
        valid_ids: List[int] = []
        failed_ids: List[int] = []

        for uid in user_ids:
            user = await self.session.get(User, uid)
            if not user:
                failed_ids.append(uid)
            else:
                valid_ids.append(uid)

        if valid_ids:
            # Dispatch a single multicast event for all valid users
            await event_bus.dispatch(
                NotificationMulticastPushEvent(
                    user_ids=valid_ids,
                    title=title,
                    message=message,
                    type=type.value,
                )
            )

        logger.info(
            f"Admin sent multicast notification to {len(valid_ids)}/{len(user_ids)} users"
        )
        return {
            "message": f"Notification sent to {len(valid_ids)} users",
            "sent_count": len(valid_ids),
            "failed_user_ids": failed_ids,
        }

    # ========== Platform Stats ==========

    async def get_platform_stats(self) -> AdminStatsResponse:
        """Get high-level platform statistics for the admin dashboard.

        Computes counts for users, courses, lessons, and audio assets.
        """
        # 1. User Stats
        total_users = (await self.session.execute(select(func.count()).select_from(User))).scalar_one()
        active_users = (await self.session.execute(select(func.count()).select_from(User).where(col(User.is_active) == True))).scalar_one()  # noqa: E712
        total_superusers = (await self.session.execute(select(func.count()).select_from(User).where(col(User.is_superuser) == True))).scalar_one()  # noqa: E712

        # 2. Course & Lesson Stats
        total_courses = (await self.session.execute(select(func.count()).select_from(Course))).scalar_one()
        total_lessons = (await self.session.execute(select(func.count()).select_from(Lesson))).scalar_one()
        total_audio_lessons = (await self.session.execute(select(func.count()).select_from(LessonAudio))).scalar_one()

        return AdminStatsResponse(
            total_users=total_users,
            active_users=active_users,
            total_superusers=total_superusers,
            total_courses=total_courses,
            total_lessons=total_lessons,
            total_audio_lessons=total_audio_lessons,
        )

    # ========== Maintenance ==========

    async def run_maintenance(self) -> dict:
        """Run all database maintenance tasks.

        Returns:
            Results from maintenance operations.
        """
        results = await self.maintenance_service.run_all_maintenance()
        logger.info(f"Admin triggered maintenance: {results}")
        return results
