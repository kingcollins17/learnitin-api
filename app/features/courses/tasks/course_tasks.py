import traceback
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from app.common.events import LogEvent, LogLevel, event_bus
from app.common.database.session import AsyncSessionLocal
from app.core.models.background_job import BackgroundJobStatus
from app.core.background_jobs.schemas import BackgroundJobUpdate
from app.core.background_jobs.background_job_service import BackgroundJobService
from app.core.models.course import Course
from app.common.config import settings
from app.common.dependencies import (
    get_image_generation_service,
    get_langchain_service,
    get_storage_service,
)
from app.core.models.credit import CreditTransactionType
from app.features.courses.schemas.course import CourseGenerationRequest
from app.features.courses.services.course_draft_service import CourseDraftService
from app.features.courses.services.course_generation_service import CourseGenerationService
from app.features.courses.services.course_service import CourseService
from app.features.credits.credit_service import CreditService


def _get_course_service(session: AsyncSession) -> CourseService:
    """Helper to create a CourseService instance with a specific session."""
    return CourseService(
        session=session,
        storage_service=get_storage_service(),
        image_gen_service=get_image_generation_service(),
    )


async def _update_job_status(
    job_service: BackgroundJobService,
    background_job_id: Optional[int],
    update_data: BackgroundJobUpdate,
) -> None:
    """Helper to update a background job if an ID was provided."""
    if background_job_id is None:
        return
    await job_service.update(background_job_id, update_data)
    await job_service.commit_all()


async def generate_course_image_background(
    course_id: int,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate an image for a course.
    """
    try:
        if not settings.STORAGE_AVAILABLE:
            if background_job_id is not None:
                async with AsyncSessionLocal() as session:
                    await _update_job_status(
                        BackgroundJobService(session),
                        background_job_id,
                        BackgroundJobUpdate(
                            status=BackgroundJobStatus.FAILED,
                            error_message="Storage service is not available",
                        ),
                    )
            return

        async with AsyncSessionLocal() as session:
            course_service = _get_course_service(session)
            job_service = BackgroundJobService(session)

            await _update_job_status(
                job_service,
                background_job_id,
                BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS),
            )

            # Fetch course to check if image already exists
            course = await session.get(Course, course_id)

            if not course:
                print(f"Course {course_id} not found during background image generation.")
                await _update_job_status(
                    job_service,
                    background_job_id,
                    BackgroundJobUpdate(
                        status=BackgroundJobStatus.FAILED,
                        error_message=f"Course {course_id} not found",
                    ),
                )
                return

            if course.image_url:
                print(f"Image already exists for course {course_id}.")
                await _update_job_status(
                    job_service,
                    background_job_id,
                    BackgroundJobUpdate(
                        status=BackgroundJobStatus.COMPLETED,
                        result_url=course.image_url,
                    ),
                )
                return

            print(f"Generating image for course {course_id}...")
            image_url = await course_service.generate_course_image(course_id)
            await course_service.commit_all()

            if image_url:
                await _update_job_status(
                    job_service,
                    background_job_id,
                    BackgroundJobUpdate(
                        status=BackgroundJobStatus.COMPLETED,
                        result_url=image_url,
                    ),
                )
            else:
                await _update_job_status(
                    job_service,
                    background_job_id,
                    BackgroundJobUpdate(
                        status=BackgroundJobStatus.FAILED,
                        error_message="Image generation failed to produce a URL",
                    ),
                )
            print(f"Image generation completed for course {course_id}")

    except Exception as e:
        traceback.print_exc()
        print(f"Failed to generate image for course {course_id}: {str(e)}")
        if background_job_id is not None:
            try:
                async with AsyncSessionLocal() as err_session:
                    await _update_job_status(
                        BackgroundJobService(err_session),
                        background_job_id,
                        BackgroundJobUpdate(
                            status=BackgroundJobStatus.FAILED,
                            error_message=str(e),
                        ),
                    )
            except Exception as job_err:
                print(f"Failed to update background job {background_job_id}: {job_err}")

        # Note: we don't dispatch the event with event_bus inside the transaction block to avoid using a closed session,
        # but we can dispatch it since EventBus does not depend on DB session
        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=f"Failed to generate image for course {course_id}: {str(e)}",
                data={
                    "course_id": course_id,
                    "error": str(e),
                    "stacktrace": traceback.format_exc(),
                },
            )
        )


async def generate_course_background(
    user_id: int,
    request_data: dict,
    background_job_id: int,
) -> None:
    """Background task to generate course outlines, save drafts, spend credits, and update job."""
    try:
        request = CourseGenerationRequest.model_validate(request_data)

        async with AsyncSessionLocal() as session:
            job_service = BackgroundJobService(session)
            await _update_job_status(
                job_service,
                background_job_id,
                BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS),
            )

            gen_service = CourseGenerationService(get_langchain_service())
            outlines = await gen_service.generate_courses(request)

            draft_service = CourseDraftService(session)
            saved_drafts = []
            for outline in outlines:
                outline.level = request.level
                draft = await draft_service.add(user_id=user_id, outline=outline)
                saved_drafts.append(draft)
            await draft_service.commit_all()

            credit_service = CreditService(session)
            await credit_service.spend_credits(
                user_id=user_id,
                amount=settings.COURSE_GENERATION_COST,
                transaction_type=CreditTransactionType.COURSE_GENERATION,
                description=f"Generated course curriculum on topic: {request.topic}",
            )
            await credit_service.commit_all()

            draft_ids = [d.id for d in saved_drafts if d.id is not None]
            primary_draft_id = draft_ids[0] if draft_ids else None

            await _update_job_status(
                job_service,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.COMPLETED,
                    resource_type="course_draft",
                    resource_id=primary_draft_id,
                    metadata_json={
                        "topic": request.topic,
                        "draft_id": primary_draft_id,
                        "draft_ids": draft_ids,
                    },
                ),
            )
    except Exception as e:
        traceback.print_exc()
        try:
            async with AsyncSessionLocal() as err_session:
                await _update_job_status(
                    BackgroundJobService(err_session),
                    background_job_id,
                    BackgroundJobUpdate(
                        status=BackgroundJobStatus.FAILED,
                        error_message=str(e),
                    ),
                )
        except Exception as job_err:
            print(f"Failed to update background job {background_job_id}: {job_err}")

        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=f"Failed to generate courses in background for user {user_id}: {str(e)}",
                data={
                    "user_id": user_id,
                    "background_job_id": background_job_id,
                    "error": str(e),
                    "stacktrace": traceback.format_exc(),
                },
            )
        )
