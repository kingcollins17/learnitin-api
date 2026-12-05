from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import delete

from app.core.models.log import Log
from .schemas import LogCreate


class LogService:
    """Service for log write operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_log(self, log_data: LogCreate) -> Log:
        """Create a new log entry."""
        message = log_data.message
        data = log_data.data

        if message and len(message) >= 255:
            data = dict(data) if data is not None else {}
            data["full_message"] = message
            message = message[:255]

        log = Log(
            level=log_data.level,
            message=message,
            data=data,
        )
        self.session.add(log)
        await self.session.commit()
        await self.session.refresh(log)
        return log

    async def delete_log(self, log_id: int) -> bool:
        """Delete a log entry."""
        log = await self.session.get(Log, log_id)
        if log:
            await self.session.delete(log)
            await self.session.commit()
            return True
        return False

    async def clear_logs(self) -> None:
        """Clear all log entries."""
        await self.session.execute(delete(Log))
        await self.session.commit()
