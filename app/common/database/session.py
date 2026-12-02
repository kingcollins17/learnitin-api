"""Async database session management with SQLModel and PostgreSQL."""

from datetime import datetime, timezone
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker, AsyncEngine
from sqlalchemy.orm import Session
from typing import AsyncGenerator
from app.common.config import settings


def _normalize_param_value(value):
    """Convert timezone-aware datetimes to naive UTC for TIMESTAMP WITHOUT TIME ZONE columns."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


@event.listens_for(Session, "before_flush")
def _normalize_orm_datetimes(session, flush_context, instances) -> None:
    """Ensure all ORM datetime attributes are naive UTC before flush/insertmany."""
    for obj in (*session.new, *session.dirty):
        for col in obj.__mapper__.column_attrs:
            val = getattr(obj, col.key, None)
            if isinstance(val, datetime) and val.tzinfo is not None:
                setattr(obj, col.key, _normalize_param_value(val))


def attach_asyncpg_utc_normalizer(target_engine: AsyncEngine) -> None:
    """Attach a listener that normalizes aware datetimes to naive UTC for asyncpg."""

    @event.listens_for(target_engine.sync_engine, "before_cursor_execute", retval=True)
    def _normalize_datetimes(conn, cursor, statement, parameters, context, executemany):
        if isinstance(parameters, dict):
            parameters = {k: _normalize_param_value(v) for k, v in parameters.items()}
        elif isinstance(parameters, (list, tuple)):
            def _norm_seq(seq):
                if isinstance(seq, dict):
                    return {k: _normalize_param_value(v) for k, v in seq.items()}
                if isinstance(seq, (list, tuple)):
                    return type(seq)(_normalize_param_value(v) for v in seq)
                return seq

            if executemany:
                parameters = type(parameters)(_norm_seq(p) for p in parameters)
            else:
                parameters = _norm_seq(parameters)
        return statement, parameters


# Create async engine for PostgreSQL
# Using asyncpg driver: postgresql+asyncpg://user:password@host:port/database
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DB_ECHO,
    future=True,
    pool_pre_ping=True,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
)
attach_asyncpg_utc_normalizer(engine)

# Create async session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency for getting async database sessions.

    Usage in FastAPI endpoints:
        async def my_endpoint(session: AsyncSession = Depends(get_async_session)):
            ...
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db() -> None:
    """Initialize database - create all tables."""
    from app.common.database.base import SQLModel

    # Import all models here to ensure they are registered with SQLModel
    from app.features.users.models import User  # noqa: F401
    from app.features.courses.models import Course, Category, SubCategory  # noqa: F401
    from app.features.modules.models import Module  # noqa: F401
    from app.features.lessons.models import Lesson, LessonGenerationState  # noqa: F401
    from app.features.quiz.models import Quiz, Question  # noqa: F401

    from app.features.subscriptions.models import (
        Subscription,
        SubscriptionUsage,
    )  # noqa: F401
    from app.features.credits.models import CreditLedger  # noqa: F401
    from app.features.logs.models import Log  # noqa: F401
    from app.features.app_configs.models import AppConfig  # noqa: F401
    from app.features.streaks.models import CourseProgressEvent, CourseDailyStreak  # noqa: F401

    async with engine.begin() as conn:
        # Create all tables
        await conn.run_sync(SQLModel.metadata.create_all)


async def close_db() -> None:
    """Close database connections."""
    await engine.dispose()
