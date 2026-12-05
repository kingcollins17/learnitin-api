"""Pydantic schemas for background jobs."""

from datetime import datetime
from typing import Any, Dict, Optional
from pydantic import BaseModel, ConfigDict, Field

from app.core.models.background_job import BackgroundJobStatus, BackgroundJobType


class BackgroundJobCreate(BaseModel):
    """Schema for creating a background job."""

    job_type: BackgroundJobType
    status: BackgroundJobStatus = BackgroundJobStatus.PENDING
    user_id: Optional[int] = None
    resource_type: Optional[str] = None
    resource_id: Optional[int] = None
    progress: int = Field(default=0, ge=0, le=100)
    metadata_json: Optional[Dict[str, Any]] = None


class BackgroundJobUpdate(BaseModel):
    """Schema for updating an existing background job."""

    status: Optional[BackgroundJobStatus] = None
    resource_type: Optional[str] = None
    resource_id: Optional[int] = None
    progress: Optional[int] = Field(default=None, ge=0, le=100)
    result_url: Optional[str] = None
    error_message: Optional[str] = None
    metadata_json: Optional[Dict[str, Any]] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class BackgroundJobResponse(BaseModel):
    """Response schema for background job details."""

    id: int
    user_id: Optional[int] = None
    job_type: BackgroundJobType
    status: BackgroundJobStatus
    resource_type: Optional[str] = None
    resource_id: Optional[int] = None
    progress: int
    result_url: Optional[str] = None
    error_message: Optional[str] = None
    metadata_json: Optional[Dict[str, Any]] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

