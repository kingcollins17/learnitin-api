"""BackgroundJob database models."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlmodel import Field, SQLModel


class BackgroundJobType(str, Enum):
    """Supported types of background generation tasks."""

    CONTENT = "content"
    IMAGE = "image"
    AUDIO = "audio"
    QUIZ = "quiz"


class BackgroundJobStatus(str, Enum):
    """Status of a background generation task."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class BackgroundJob(SQLModel, table=True):
    """BackgroundJob table for tracking background generation tasks."""

    __tablename__ = "background_jobs"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
            index=True,
        ),
    )
    job_type: BackgroundJobType = Field(
        sa_column=Column(String(50), nullable=False, index=True)
    )
    status: BackgroundJobStatus = Field(
        default=BackgroundJobStatus.PENDING,
        sa_column=Column(String(50), nullable=False, index=True),
    )
    resource_type: Optional[str] = Field(
        default=None,
        sa_column=Column(String(100), nullable=True, index=True),
    )
    resource_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, nullable=True, index=True),
    )
    progress: int = Field(default=0)
    result_url: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    error_message: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    metadata_json: Optional[Dict[str, Any]] = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    started_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    completed_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime, nullable=False, index=True),
    )
    updated_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime, nullable=True)
    )

    class Config:
        """Pydantic config."""

        from_attributes = True

