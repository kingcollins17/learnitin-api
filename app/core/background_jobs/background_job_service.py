"""Service for managing background generation jobs."""

from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, desc, select

from app.common.service import Commitable
from app.core.models.background_job import BackgroundJob, BackgroundJobStatus, BackgroundJobType
from .schemas import BackgroundJobCreate, BackgroundJobUpdate

ACTIVE_JOB_STATUSES: Tuple[BackgroundJobStatus, ...] = (
    BackgroundJobStatus.PENDING,
    BackgroundJobStatus.IN_PROGRESS,
)


class BackgroundJobService(Commitable):
    """Unified service for creating, updating, and querying background generation jobs."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def add(
        self,
        job_data: BackgroundJobCreate,
        deduplicate: bool = True,
    ) -> Tuple[bool, BackgroundJob]:
        """
        Create a new background job, or return an existing active job for the same resource.

        Returns `(created, job)`.
        """
        if (
            deduplicate
            and job_data.resource_type is not None
            and job_data.resource_id is not None
        ):
            existing = await self.list(
                job_type=job_data.job_type,
                resource_type=job_data.resource_type,
                resource_id=job_data.resource_id,
                statuses=ACTIVE_JOB_STATUSES,
                limit=1,
            )
            if existing:
                return False, existing[0]

        now_utc = datetime.now(timezone.utc)
        started_at = now_utc if job_data.status == BackgroundJobStatus.IN_PROGRESS else None

        job = BackgroundJob(
            user_id=job_data.user_id,
            job_type=job_data.job_type,
            status=job_data.status,
            resource_type=job_data.resource_type,
            resource_id=job_data.resource_id,
            progress=job_data.progress,
            metadata_json=job_data.metadata_json,
            started_at=started_at,
            created_at=now_utc,
        )
        self.session.add(job)
        await self.session.flush()
        await self.session.refresh(job)
        return True, job

    async def get_by_id(self, job_id: int) -> Optional[BackgroundJob]:
        """Retrieve a background job by ID."""
        query = select(BackgroundJob).where(col(BackgroundJob.id) == job_id)
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def list(
        self,
        job_type: Optional[BackgroundJobType] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[int] = None,
        statuses: Optional[Sequence[BackgroundJobStatus | str]] = None,
        limit: Optional[int] = None,
    ) -> List[BackgroundJob]:
        """Query background jobs with optional filters, ordered newest-first."""
        query = select(BackgroundJob)
        if job_type is not None:
            query = query.where(col(BackgroundJob.job_type) == job_type)
        if resource_type is not None:
            query = query.where(col(BackgroundJob.resource_type) == resource_type)
        if resource_id is not None:
            query = query.where(col(BackgroundJob.resource_id) == resource_id)
        if statuses:
            query = query.where(col(BackgroundJob.status).in_(list(statuses)))

        query = query.order_by(desc(col(BackgroundJob.id)))
        if limit is not None:
            query = query.limit(limit)

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def update(
        self, job_id: int, update_data: BackgroundJobUpdate
    ) -> Optional[BackgroundJob]:
        """Update an existing background job's status and fields."""
        job = await self.get_by_id(job_id)
        if not job:
            return None

        now_utc = datetime.now(timezone.utc)
        payload = update_data.model_dump(exclude_unset=True)

        for field_name, value in payload.items():
            setattr(job, field_name, value)

        if (
            update_data.status == BackgroundJobStatus.IN_PROGRESS
            and job.started_at is None
            and "started_at" not in payload
        ):
            job.started_at = now_utc

        if (
            update_data.status in (BackgroundJobStatus.COMPLETED, BackgroundJobStatus.FAILED)
            and job.completed_at is None
            and "completed_at" not in payload
        ):
            job.completed_at = now_utc

        if update_data.status == BackgroundJobStatus.COMPLETED and "progress" not in payload:
            job.progress = 100

        job.updated_at = now_utc
        self.session.add(job)
        await self.session.flush()
        await self.session.refresh(job)
        return job
