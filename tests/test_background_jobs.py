"""Tests for BackgroundJob service and API endpoint."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.dependencies import get_background_job_service
from app.common.deps import get_current_active_user
from app.core.models.background_job import (
    BackgroundJob,
    BackgroundJobStatus,
    BackgroundJobType,
)
from app.core.background_jobs.schemas import (
    BackgroundJobCreate,
    BackgroundJobUpdate,
)
from app.core.background_jobs.background_job_service import BackgroundJobService
from app.main import app


def _make_job(
    job_id: int = 1,
    user_id: int | None = 10,
    job_type: BackgroundJobType = BackgroundJobType.CONTENT,
    status: BackgroundJobStatus = BackgroundJobStatus.PENDING,
) -> BackgroundJob:
    return BackgroundJob(
        id=job_id,
        user_id=user_id,
        job_type=job_type,
        status=status,
        resource_type="lesson",
        resource_id=42,
        progress=0,
        created_at=datetime.now(timezone.utc),
    )


def _mock_session(scalar_return=None) -> MagicMock:
    session = MagicMock(spec=AsyncSession)
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.commit = AsyncMock()
    execute_result = MagicMock()
    execute_result.scalar_one_or_none = MagicMock(return_value=scalar_return)
    scalars_result = MagicMock()
    scalars_result.all = MagicMock(return_value=[] if scalar_return is None else [scalar_return])
    execute_result.scalars = MagicMock(return_value=scalars_result)
    session.execute = AsyncMock(return_value=execute_result)
    return session


@pytest.mark.asyncio
async def test_service_add_sets_started_at_when_in_progress() -> None:
    session = _mock_session()
    service = BackgroundJobService(session)

    created, job = await service.add(
        BackgroundJobCreate(
            job_type=BackgroundJobType.IMAGE,
            status=BackgroundJobStatus.IN_PROGRESS,
            user_id=10,
            resource_type="course",
            resource_id=7,
        )
    )

    assert created is True
    session.add.assert_called_once()
    session.flush.assert_awaited_once()
    session.refresh.assert_awaited_once_with(job)
    assert job.job_type == BackgroundJobType.IMAGE
    assert job.status == BackgroundJobStatus.IN_PROGRESS
    assert job.started_at is not None


@pytest.mark.asyncio
async def test_service_add_deduplicates_active_job() -> None:
    existing = _make_job(job_id=22, job_type=BackgroundJobType.CONTENT, status=BackgroundJobStatus.IN_PROGRESS)
    session = _mock_session(scalar_return=existing)
    service = BackgroundJobService(session)

    created, job = await service.add(
        BackgroundJobCreate(
            job_type=BackgroundJobType.CONTENT,
            status=BackgroundJobStatus.PENDING,
            user_id=10,
            resource_type="lesson",
            resource_id=42,
        )
    )

    assert created is False
    assert job.id == 22
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_service_update_transitions_and_timestamps() -> None:
    existing = _make_job(job_id=5, job_type=BackgroundJobType.AUDIO)
    session = _mock_session(scalar_return=existing)
    service = BackgroundJobService(session)

    in_progress = await service.update(
        5, BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS, progress=50)
    )
    assert in_progress is not None
    assert in_progress.status == BackgroundJobStatus.IN_PROGRESS
    assert in_progress.progress == 50
    assert in_progress.started_at is not None
    assert in_progress.completed_at is None

    completed = await service.update(
        5,
        BackgroundJobUpdate(
            status=BackgroundJobStatus.COMPLETED,
            result_url="https://cdn.example.com/audio.mp3",
        ),
    )
    assert completed is not None
    assert completed.status == BackgroundJobStatus.COMPLETED
    assert completed.progress == 100
    assert completed.result_url == "https://cdn.example.com/audio.mp3"
    assert completed.completed_at is not None
    assert completed.updated_at is not None


@pytest.mark.asyncio
async def test_service_update_returns_none_when_missing() -> None:
    session = _mock_session(scalar_return=None)
    service = BackgroundJobService(session)

    result = await service.update(
        999, BackgroundJobUpdate(status=BackgroundJobStatus.FAILED, error_message="boom")
    )
    assert result is None


@pytest.mark.asyncio
async def test_get_background_job_detail_endpoint() -> None:
    job = _make_job(job_id=12, user_id=10, job_type=BackgroundJobType.CONTENT)
    mock_service = MagicMock(spec=BackgroundJobService)
    mock_service.get_by_id = AsyncMock(return_value=job)

    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(id=10)
    app.dependency_overrides[get_background_job_service] = lambda: mock_service
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get("/api/v1/background-jobs/12")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status_code"] == 200
        assert body["details"] == "Background job retrieved successfully"
        assert body["data"]["id"] == 12
        assert body["data"]["job_type"] == "content"
        assert body["data"]["status"] == "pending"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_get_background_job_detail_not_found_and_forbidden() -> None:
    mock_service = MagicMock(spec=BackgroundJobService)
    mock_service.get_by_id = AsyncMock(return_value=None)

    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(id=10)
    app.dependency_overrides[get_background_job_service] = lambda: mock_service
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            not_found = await client.get("/api/v1/background-jobs/999")
            assert not_found.status_code == 404

            mock_service.get_by_id = AsyncMock(
                return_value=_make_job(job_id=15, user_id=99)
            )
            forbidden = await client.get("/api/v1/background-jobs/15")
            assert forbidden.status_code == 403
    finally:
        app.dependency_overrides.clear()
