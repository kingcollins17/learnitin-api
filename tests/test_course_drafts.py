"""Tests for CourseDraft service and course draft / create-from-draft endpoints."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.dependencies import (
    get_course_draft_service,
    get_course_generation_service,
    get_course_service,
    get_credit_service,
)
from app.common.deps import HasSufficientCredits, get_current_active_user
from app.features.courses.services.course_draft_service import CourseDraftService
from app.core.models import CourseDraft, CourseLevel, LearningPace
from app.features.courses.schemas.course import (
    CourseDraftUpdate,
    CourseOutline,
    CourseResponse,
    LessonOverview,
    ModuleOverview,
)
from app.main import app


def _sample_outline(title: str = "Python Mastery") -> CourseOutline:
    return CourseOutline(
        title=title,
        description="Learn Python from scratch",
        duration="2 weeks",
        level=CourseLevel.BEGINNER,
        outline=[
            ModuleOverview(
                title="Basics",
                description="Core syntax",
                duration="1 week",
                objectives=["Variables", "Loops"],
                lessons=[
                    LessonOverview(
                        title="Hello World",
                        objectives=["Print output"],
                        duration="15 minutes",
                    )
                ],
            )
        ],
    )


def _sample_draft(draft_id: int = 1, user_id: int = 10) -> CourseDraft:
    outline = _sample_outline()
    return CourseDraft(
        id=draft_id,
        user_id=user_id,
        title=outline.title,
        draft_json=outline.model_dump(mode="json"),
        created_at=datetime.now(timezone.utc),
    )


def _mock_session(scalar_return=None, scalars_return=None) -> MagicMock:
    session = MagicMock(spec=AsyncSession)
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    execute_result = MagicMock()
    execute_result.scalar_one_or_none = MagicMock(return_value=scalar_return)
    scalars_result = MagicMock()
    scalars_result.all = MagicMock(return_value=scalars_return or [])
    execute_result.scalars = MagicMock(return_value=scalars_result)
    session.execute = AsyncMock(return_value=execute_result)
    return session


@pytest.mark.asyncio
async def test_draft_service_add_and_update() -> None:
    session = _mock_session()
    service = CourseDraftService(session)
    outline = _sample_outline("Async Python")

    draft = await service.add(user_id=10, outline=outline)
    session.add.assert_called_once()
    session.flush.assert_awaited_once()
    assert draft.user_id == 10
    assert draft.title == "Async Python"
    assert draft.draft_json["title"] == "Async Python"

    updated = await service.update(
        draft,
        CourseDraftUpdate(title="Async Python Updated"),
    )
    assert updated.title == "Async Python Updated"
    assert updated.updated_at is not None


@pytest.mark.asyncio
async def test_generate_courses_triggers_background_job() -> None:
    from unittest.mock import patch
    from app.common.dependencies import get_background_job_service
    from app.core.models.background_job import (
        BackgroundJob,
        BackgroundJobStatus,
        BackgroundJobType,
    )

    now = datetime.now(timezone.utc)
    job = BackgroundJob(
        id=99,
        user_id=10,
        job_type=BackgroundJobType.CONTENT,
        status=BackgroundJobStatus.PENDING,
        resource_type="course_draft",
        progress=0,
        metadata_json={"topic": "FastAPI"},
        created_at=now,
    )

    mock_job_service = MagicMock()
    mock_job_service.add = AsyncMock(return_value=(True, job))
    mock_job_service.commit_all = AsyncMock()

    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(
        id=10, credits=100
    )
    app.dependency_overrides[get_background_job_service] = lambda: mock_job_service
    for route in app.routes:
        if getattr(route, "path", "") == "/api/v1/courses/generate":
            for dep in route.dependant.dependencies:
                if isinstance(dep.call, HasSufficientCredits):
                    app.dependency_overrides[dep.call] = lambda: SimpleNamespace(id=10, credits=100)

    try:
        with patch(
            "app.features.courses.routers.courses_router.generate_course_background",
            new=AsyncMock(),
        ) as mock_bg_task:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.post(
                    "/api/v1/courses/generate",
                    json={"topic": "FastAPI", "level": "beginner"},
                )

        assert resp.status_code == 202
        body = resp.json()
        assert body["data"]["id"] == 99
        assert body["data"]["status"] == "pending"
        assert body["data"]["resource_type"] == "course_draft"
        mock_job_service.add.assert_awaited_once()
        mock_job_service.commit_all.assert_awaited_once()
        mock_bg_task.assert_awaited_once()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_generate_course_background_saves_draft_id_to_job() -> None:
    from unittest.mock import patch
    from app.core.models.background_job import BackgroundJobStatus
    from app.features.courses.tasks.course_tasks import generate_course_background

    outline = _sample_outline("FastAPI 101")
    draft = _sample_draft(draft_id=77, user_id=10)

    mock_session = AsyncMock()
    mock_session_cm = AsyncMock()
    mock_session_cm.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session_cm.__aexit__ = AsyncMock(return_value=False)

    mock_job_service = MagicMock()
    mock_job_service.update = AsyncMock()
    mock_job_service.commit_all = AsyncMock()

    mock_gen_service = MagicMock()
    mock_gen_service.generate_courses = AsyncMock(return_value=[outline])

    mock_draft_service = MagicMock(spec=CourseDraftService)
    mock_draft_service.add = AsyncMock(return_value=draft)
    mock_draft_service.commit_all = AsyncMock()

    mock_credit_service = MagicMock()
    mock_credit_service.spend_credits = AsyncMock()
    mock_credit_service.commit_all = AsyncMock()

    with (
        patch(
            "app.features.courses.tasks.course_tasks.AsyncSessionLocal",
            return_value=mock_session_cm,
        ),
        patch(
            "app.features.courses.tasks.course_tasks.BackgroundJobService",
            return_value=mock_job_service,
        ),
        patch(
            "app.features.courses.tasks.course_tasks.CourseGenerationService",
            return_value=mock_gen_service,
        ),
        patch(
            "app.features.courses.tasks.course_tasks.CourseDraftService",
            return_value=mock_draft_service,
        ),
        patch(
            "app.features.courses.tasks.course_tasks.CreditService",
            return_value=mock_credit_service,
        ),
        patch("app.features.courses.tasks.course_tasks.get_langchain_service"),
    ):
        await generate_course_background(
            user_id=10,
            request_data={"topic": "FastAPI", "level": "beginner"},
            background_job_id=99,
        )

    mock_draft_service.add.assert_awaited_once()
    mock_credit_service.spend_credits.assert_awaited_once()
    final_update = mock_job_service.update.call_args_list[-1].args[1]
    assert final_update.status == BackgroundJobStatus.COMPLETED
    assert final_update.resource_type == "course_draft"
    assert final_update.resource_id == 77
    assert final_update.metadata_json["draft_id"] == 77
    assert final_update.metadata_json["draft_ids"] == [77]


@pytest.mark.asyncio
async def test_create_course_from_draft() -> None:
    draft = _sample_draft(draft_id=55, user_id=10)
    mock_draft_service = MagicMock(spec=CourseDraftService)
    mock_draft_service.get_by_id = AsyncMock(return_value=draft)
    mock_draft_service.delete = AsyncMock()
    mock_draft_service.commit_all = AsyncMock()

    course_resp = CourseResponse(
        id=101,
        user_id=10,
        title="Python Mastery",
        description="Learn Python from scratch",
        duration="2 weeks",
        learning_pace=LearningPace.BALANCED,
        level=CourseLevel.BEGINNER,
        is_public=False,
        popularity_score=0.0,
        total_enrollees=1,
        created_at=datetime.now(timezone.utc),
    )
    mock_course_service = MagicMock()
    mock_course_service.create_course = AsyncMock(return_value=course_resp)
    mock_course_service.enroll_course = AsyncMock()

    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(id=10)
    app.dependency_overrides[get_course_draft_service] = lambda: mock_draft_service
    app.dependency_overrides[get_course_service] = lambda: mock_course_service
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/courses/create",
                json={"draft_id": 55},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["id"] == 101
        mock_course_service.create_course.assert_awaited_once()
        mock_course_service.enroll_course.assert_awaited_once_with(10, 101)
        mock_draft_service.delete.assert_awaited_once_with(draft)
        mock_draft_service.commit_all.assert_awaited_once()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_draft_crud_endpoints() -> None:
    from app.common.database.session import get_async_session

    draft = _sample_draft(draft_id=33, user_id=10)
    mock_draft_service = MagicMock(spec=CourseDraftService)
    mock_draft_service.get_by_id = AsyncMock(return_value=draft)
    mock_draft_service.update = AsyncMock(return_value=draft)
    mock_draft_service.delete = AsyncMock()
    mock_draft_service.commit_all = AsyncMock()

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [draft]
    mock_exec_result = MagicMock()
    mock_exec_result.scalars.return_value = mock_scalars
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_exec_result)

    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(id=10)
    app.dependency_overrides[get_course_draft_service] = lambda: mock_draft_service
    app.dependency_overrides[get_async_session] = lambda: mock_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            list_resp = await client.get("/api/v1/courses/drafts")
            assert list_resp.status_code == 200
            assert list_resp.json()["data"][0]["id"] == 33

            filtered_resp = await client.get(
                "/api/v1/courses/drafts?draft_ids=33&draft_ids=44"
            )
            assert filtered_resp.status_code == 200
            assert filtered_resp.json()["data"][0]["id"] == 33

            detail_resp = await client.get("/api/v1/courses/drafts/33")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["data"]["id"] == 33

            patch_resp = await client.patch(
                "/api/v1/courses/drafts/33", json={"title": "Renamed"}
            )
            assert patch_resp.status_code == 200

            del_resp = await client.delete("/api/v1/courses/drafts/33")
            assert del_resp.status_code == 200
            assert del_resp.json()["data"]["deleted"] is True
    finally:
        app.dependency_overrides.clear()

