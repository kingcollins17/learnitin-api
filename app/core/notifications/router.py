"""Notification API endpoints."""

import traceback
from typing import List, Optional
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func
from sqlmodel import col, desc, select

from app.common.database.session import get_async_session
from app.common.deps import get_current_active_user
from app.common.responses import ApiResponse, success_response
from app.core.models.notification import Notification
from app.core.models.user import User
from .notification_service import NotificationService


def _get_notification_service(
    session: AsyncSession = Depends(get_async_session),
) -> NotificationService:
    """Local dependency to avoid circular import with app.common.dependencies."""
    return NotificationService(session)


from .schemas import NotificationResponse, NotificationUpdate, NotificationCreate
from app.common.events import event_bus, NotificationInAppPushEvent, InAppEventType
import random

router = APIRouter()


@router.get("/", response_model=ApiResponse[List[NotificationResponse]])
async def get_my_notifications(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(20, ge=1, le=100, description="Items per page"),
    session: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """
    Get current user's notifications.
    """
    try:
        assert current_user.id
        skip = (page - 1) * per_page
        statement = (
            select(Notification)
            .where(Notification.user_id == current_user.id)
            .order_by(desc(col(Notification.created_at)))
            .offset(skip)
            .limit(per_page)
        )
        notifications = list((await session.execute(statement)).scalars().all())
        return success_response(
            data=notifications,
            details=f"Retrieved {len(notifications)} notification(s)",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch notifications: {str(e)}",
        )


@router.get("/unread-count", response_model=ApiResponse[int])
async def get_unread_count(
    session: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """
    Get count of unread notifications.
    """
    try:
        assert current_user.id
        statement = (
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.user_id == current_user.id,
                Notification.is_read == False,  # noqa: E712
            )
        )
        count = (await session.execute(statement)).scalar_one() or 0
        return success_response(data=count)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch unread count: {str(e)}",
        )


@router.put("/{notification_id}/read", response_model=ApiResponse[NotificationResponse])
async def mark_as_read(
    notification_id: int,
    service: NotificationService = Depends(_get_notification_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Mark a notification as read.
    """
    try:
        assert current_user.id
        notification = await service.mark_as_read(
            notification_id=notification_id, user_id=current_user.id
        )
        return success_response(
            data=notification, details="Notification marked as read"
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update notification: {str(e)}",
        )


@router.put("/read-all", response_model=ApiResponse[int])
async def mark_all_as_read(
    service: NotificationService = Depends(_get_notification_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Mark all notifications as read for current user.
    """
    try:
        assert current_user.id
        count = await service.mark_all_as_read(user_id=current_user.id)
        await service.commit_all()
        return success_response(data=count, details=f"Marked {count} items as read")
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update notifications: {str(e)}",
        )


@router.delete("/{notification_id}", response_model=ApiResponse[bool])
async def delete_notification(
    notification_id: int,
    service: NotificationService = Depends(_get_notification_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Delete a notification.
    """
    try:
        assert current_user.id
        await service.delete_notification(
            notification_id=notification_id, user_id=current_user.id
        )
        await service.commit_all()
        return success_response(data=True, details="Notification deleted")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete notification: {str(e)}",
        )


@router.post("/test-create", response_model=ApiResponse[NotificationResponse])
async def test_create_notification(
    notification_data: NotificationCreate,
    service: NotificationService = Depends(_get_notification_service),
):
    """
    Unprotected endpoint to create a notification for testing.
    """
    try:
        notification = await service.create_notification(notification_data)
        await service.commit_all()
        return success_response(data=notification, details="Test notification created")
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create test notification: {str(e)}",
        )


@router.get("/test-fire", response_model=ApiResponse[dict])
async def test_fire_notification(user_id: int):
    """
    Fire a random NotificationInAppPushEvent for testing.
    """
    titles = [
        "New Course Available",
        "Lesson Completed!",
        "Streak Updated",
        "Achievement Unlocked",
        "Audio Ready",
    ]
    messages = [
        "Check out our new course on FastAPI!",
        "Great job on completing your daily lesson.",
        "You've hit a 7-day streak! Keep it up.",
        "You've earned the 'Fast Learner' badge.",
        "Your lesson audio has been generated successfully.",
    ]
    types = ["info", "success", "warning", "error"]

    event = NotificationInAppPushEvent(
        user_id=user_id,
        notification_id=random.randint(1000, 9999),
        title=random.choice(titles),
        message=random.choice(messages),
        type=random.choice(types),
        # in_app_event=random.choice(list(InAppEventType)),
        in_app_event=InAppEventType.AUDIO_READY,
        data={"lesson_id": random.randint(1, 100)},
    )

    event_bus.dispatch(event)

    return success_response(
        data={
            "user_id": user_id,
            "title": event.title,
            "message": event.message,
            "type": event.type,
            "in_app_event": event.in_app_event,
        },
        details="Random notification event emitted",
    )
