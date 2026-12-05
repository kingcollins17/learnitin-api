"""Service for notification write operations and push dispatch."""

from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import update
from fastapi import HTTPException, status

from app.core.models.notification import Notification
from .schemas import NotificationCreate
from app.common.service import Commitable
from app.common.events import event_bus, NotificationInAppPushEvent


class NotificationService(Commitable):
    """Service for notification write operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit active database session."""
        await self.session.commit()

    async def create_notification(
        self, notification_data: NotificationCreate
    ) -> Notification:
        """Create a notification and trigger in-app push event."""
        notification = Notification(
            user_id=notification_data.user_id,
            title=notification_data.title,
            message=notification_data.message,
            type=notification_data.type,
            data=notification_data.data,
        )

        self.session.add(notification)
        await self.session.commit()
        await self.session.refresh(notification)

        in_app_event = None
        if notification_data.data and "in_app_event" in notification_data.data:
            in_app_event = notification_data.data["in_app_event"]

        event_bus.dispatch(
            NotificationInAppPushEvent(
                user_id=notification.user_id,
                notification_id=notification.id,
                title=notification.title,
                message=notification.message,
                type=notification.type,
                in_app_event=in_app_event,
                data=notification.data,
                created_at=notification.created_at.isoformat(),
            )
        )

        return notification

    async def mark_as_read(self, notification_id: int, user_id: int) -> Notification:
        """Mark a notification as read."""
        notification = await self.session.get(Notification, notification_id)

        if not notification:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Notification not found",
            )

        if notification.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to update this notification",
            )

        notification.is_read = True
        notification.updated_at = datetime.now(timezone.utc)
        self.session.add(notification)
        await self.session.commit()
        await self.session.refresh(notification)
        return notification

    async def mark_all_as_read(self, user_id: int) -> int:
        """Mark all notifications as read for a user."""
        statement = (
            update(Notification)
            .where(Notification.user_id == user_id, Notification.is_read == False)  # noqa: E712
            .values(is_read=True)
        )
        result = await self.session.execute(statement)
        await self.session.commit()
        return result.rowcount  # type: ignore

    async def delete_notification(self, notification_id: int, user_id: int) -> None:
        """Delete a notification."""
        notification = await self.session.get(Notification, notification_id)

        if not notification:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Notification not found",
            )

        if notification.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to delete this notification",
            )

        await self.session.delete(notification)
        await self.session.commit()
