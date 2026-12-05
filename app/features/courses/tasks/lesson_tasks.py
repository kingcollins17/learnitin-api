import traceback
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select
from app.features.courses.services.lesson_service import LessonService, UserLessonService
from app.features.courses.services.quiz_service import QuizService
from datetime import datetime, timezone
from app.common.events import (
    event_bus,
    AudioReadyEvent,
    AudioGenerationFailedEvent,
    NotificationInAppPushEvent,
    InAppEventType,
    LogEvent,
    LogLevel,
)


from app.core.models.background_job import BackgroundJobStatus
from app.core.background_jobs.schemas import BackgroundJobUpdate
from app.core.background_jobs.background_job_service import BackgroundJobService
from app.core.notifications.notification_service import NotificationService
from app.core.notifications.schemas import NotificationCreate
from app.core.models.course import Course
from app.core.models.lesson import Lesson
from app.core.models.module import Module
from app.core.models.notification import NotificationType
from app.core.models.quiz import Quiz
from app.features.credits.credit_service import CreditService
from app.core.models.credit import CreditTransactionType


def _join_audio_urls(audios) -> Optional[str]:
    """Join non-empty audio URLs with a comma."""
    urls = [audio.audio_url for audio in audios if getattr(audio, "audio_url", None)]
    return ",".join(urls) if urls else None


async def _update_background_job(
    session: AsyncSession,
    background_job_id: Optional[int],
    update_data: BackgroundJobUpdate,
) -> None:
    """Update a BackgroundJob record if an ID was provided."""
    if background_job_id is None:
        return
    job_service = BackgroundJobService(session)
    await job_service.update(background_job_id, update_data)
    await job_service.commit_all()


async def generate_audio_background(
    lesson_id: int,
    lesson_service: LessonService,
    credit_service: CreditService,
    user_id: Optional[int] = None,
    provider: Optional[str] = None,
    user_lesson_service: Optional[UserLessonService] = None,
    refund_on_error: bool = False,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate audio for a lesson.
    """
    try:
        await _update_background_job(
            lesson_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS),
        )

        # 1. Get the lesson
        lesson = await lesson_service.get_lesson_by_id(lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background audio generation.")
            await _update_background_job(
                lesson_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson {lesson_id} not found",
                ),
            )
            return

        # Check if audio parts already exist
        existing_audios = await lesson_service.get_audios_by_lesson_id(lesson_id)
        if existing_audios:
            print(
                f"Audio parts already exist for lesson {lesson_id} ({len(existing_audios)} parts)."
            )
            # Still publish completed if user is waiting
            if user_id:
                await event_bus.dispatch(
                    AudioReadyEvent(
                        user_id=user_id,
                        lesson_id=lesson_id,
                        title=lesson.title,
                        count=len(existing_audios),
                    )
                )
                # Dispatch transient notification
                await event_bus.dispatch(
                    NotificationInAppPushEvent(
                        user_id=user_id,
                        title="Audio Ready",
                        message=f"Audio for '{lesson.title}' is ready to listen.",
                        type="success",
                        in_app_event=InAppEventType.AUDIO_READY,
                        data={"lesson_id": lesson_id, "audio_ready": "true"},
                        created_at=datetime.now(timezone.utc).isoformat(),
                    )
                )
            await _update_background_job(
                lesson_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.COMPLETED,
                    result_url=_join_audio_urls(existing_audios),
                ),
            )
            return

        if not lesson.content:
            print(f"Lesson content is empty for {lesson_id}, cannot generate audio.")
            await _update_background_job(
                lesson_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson content is empty for {lesson_id}",
                ),
            )
            return

        print(f"Generating audio for lesson {lesson_id} using {provider}...")
        created_audios = await lesson_service.generate_audio_from_content(
            lesson_id, provider=provider
        )

        print(
            f"Audio generation completed for lesson {lesson_id}: {len(created_audios)} parts created"
        )

        await _update_background_job(
            lesson_service.session,
            background_job_id,
            BackgroundJobUpdate(
                status=BackgroundJobStatus.COMPLETED,
                result_url=_join_audio_urls(created_audios),
            ),
        )

        # Publish completion events
        if user_id:
            # 1. Dispatch AudioReadyEvent, no handler listening, comment out for now
            # await event_bus.dispatch(
            #     AudioReadyEvent(
            #         user_id=user_id,
            #         lesson_id=lesson_id,
            #         title=lesson.title,
            #         count=len(created_audios),
            #     )
            # )
            # 2. Dispatch transient notification (WS only, not in DB)
            await event_bus.dispatch(
                NotificationInAppPushEvent(
                    user_id=user_id,
                    title="Audio Ready",
                    message=f"Audio for '{lesson.title}' is now ready to listen.",
                    type="success",
                    in_app_event=InAppEventType.AUDIO_READY,
                    data={"lesson_id": lesson_id},
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            )

    except Exception as e:
        traceback.print_exc()
        error_msg = f"Failed to generate audio for lesson {lesson_id}: {str(e)}"
        print(error_msg)

        await _update_background_job(
            lesson_service.session,
            background_job_id,
            BackgroundJobUpdate(
                status=BackgroundJobStatus.FAILED,
                error_message=error_msg,
            ),
        )


async def generate_quiz_background(
    lesson_id: int,
    quiz_service: QuizService,
    notification_service: NotificationService,
    user_id: int,
    question_count: int = 10,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate and save a quiz for a lesson.
    """
    try:
        await _update_background_job(
            quiz_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS),
        )

        # 1. Get the lesson
        lesson = await quiz_service.session.get(Lesson, lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background quiz generation.")
            await _update_background_job(
                quiz_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson {lesson_id} not found",
                ),
            )
            return

        # 2. Check if quiz already exists
        existing_quiz = (
            await quiz_service.session.execute(
                select(Quiz).where(Quiz.lesson_id == lesson_id)
            )
        ).scalar_one_or_none()
        if existing_quiz:
            print(f"Quiz already exists for lesson {lesson_id}.")
            await _update_background_job(
                quiz_service.session,
                background_job_id,
                BackgroundJobUpdate(status=BackgroundJobStatus.COMPLETED),
            )
            return

        if not lesson.content:
            print(f"Lesson content is empty for {lesson_id}, cannot generate quiz.")
            await _update_background_job(
                quiz_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson content is empty for {lesson_id}",
                ),
            )
            return

        print(f"Generating quiz for lesson {lesson_id}...")
        await quiz_service.generate_and_save_quiz(
            lesson=lesson,
            question_count=question_count,
        )
        print(f"Quiz generated and saved for lesson {lesson_id}")

        await notification_service.create_notification(
            notification_data=NotificationCreate(
                user_id=user_id,
                title="Quiz Ready",
                message=f"The quiz for '{lesson.title}' is now ready.",
                type=NotificationType.INFO,
                data={
                    "lesson_id": lesson_id,
                    "quiz_ready": "true",
                },
            )
        )
        await _update_background_job(
            quiz_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.COMPLETED),
        )
    except Exception as e:
        traceback.print_exc()
        error_msg = f"Failed to generate quiz for lesson {lesson_id}: {str(e)}"
        print(error_msg)
        await _update_background_job(
            quiz_service.session,
            background_job_id,
            BackgroundJobUpdate(
                status=BackgroundJobStatus.FAILED,
                error_message=error_msg,
            ),
        )
        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=error_msg,
                data={
                    "lesson_id": lesson_id,
                    "user_id": user_id,
                    "error": str(e),
                    "stacktrace": traceback.format_exc(),
                },
            )
        )

        # Publish failure event
        if user_id:
            if user_lesson_service and refund_on_error:
                try:
                    await user_lesson_service.revert_audio_lock_on_error(user_id, lesson_id)
                    await user_lesson_service.commit_all()
                except Exception as rev_err:
                    print(f"Failed to revert audio lock: {rev_err}")

            
        
        # Dispatch error log event
        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=error_msg,
                data={
                    "lesson_id": lesson_id,
                    "user_id": user_id,
                    "error": str(e),
                    "stacktrace": traceback.format_exc(),
                },
            )
        )


async def generate_lesson_content_background(
    lesson_id: int,
    lesson_service: LessonService,
    notification_service: NotificationService,
    credit_service: CreditService,
    user_id: int,
    course_id: int,
    module_id: int,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate lesson content.
    """
    try:
        await _update_background_job(
            lesson_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS),
        )
        # 1. Get the lesson
        lesson = await lesson_service.get_lesson_by_id(lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background content generation.")
            await _update_background_job(
                lesson_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson {lesson_id} not found",
                ),
            )
            return

        # Check if content already exists
        if lesson.content:
            print(f"Content already exists for lesson {lesson_id}.")
            await _update_background_job(
                lesson_service.session,
                background_job_id,
                BackgroundJobUpdate(status=BackgroundJobStatus.COMPLETED),
            )
            return

        # Fetch course and module details for context
        course = await lesson_service.session.get(Course, course_id)
        module = await lesson_service.session.get(Module, module_id)

        if not course or not module:
            print(f"Course or Module not found for lesson {lesson_id}.")
            await _update_background_job(
                lesson_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Course or Module not found for lesson {lesson_id}",
                ),
            )
            return

        print(f"Generating content for lesson {lesson_id}...")
        generated_content = (
            await lesson_service.generation_service.generate_lesson_content(
                course=course,
                module=module,
                lesson=lesson,
            )
        )

        # Update lesson with generated content
        await lesson_service.update_lesson(
            lesson_id=lesson_id,
            lesson_update={"content": generated_content},
        )
        await lesson_service.session.commit()
        print(f"Content generated and saved for lesson {lesson_id}")

        # Spend credits

        await credit_service.spend_credits(
            user_id=user_id,
            amount=lesson.credit_cost,
            transaction_type=CreditTransactionType.LESSON_UNLOCK,
            description=f"Unlocked lesson content: {lesson.title}",
            reference_id=str(lesson_id),
            reference_type="lesson",
        )
        await credit_service.commit_all()

        # Dispatch in-app notification
        await notification_service.create_notification(
            notification_data=NotificationCreate(
                user_id=user_id,
                title="Lesson Ready",
                message=f"The content for '{lesson.title}' is now ready.",
                type=NotificationType.INFO,
                data={
                    "lesson_id": lesson_id,
                    "lesson_ready": "true",
                    "in_app_event": InAppEventType.LESSON_READY,
                },
            )
        )
        await _update_background_job(
            lesson_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.COMPLETED),
        )

    except Exception as e:
        traceback.print_exc()
        error_msg = f"Failed to generate content for lesson {lesson_id}: {str(e)}"
        print(error_msg)
        await _update_background_job(
            lesson_service.session,
            background_job_id,
            BackgroundJobUpdate(
                status=BackgroundJobStatus.FAILED,
                error_message=error_msg,
            ),
        )


async def generate_quiz_background(
    lesson_id: int,
    quiz_service: QuizService,
    notification_service: NotificationService,
    user_id: int,
    question_count: int = 10,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate and save a quiz for a lesson.
    """
    try:
        await _update_background_job(
            quiz_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.IN_PROGRESS),
        )

        # 1. Get the lesson
        lesson = await quiz_service.session.get(Lesson, lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background quiz generation.")
            await _update_background_job(
                quiz_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson {lesson_id} not found",
                ),
            )
            return

        # 2. Check if quiz already exists
        existing_quiz = (
            await quiz_service.session.execute(
                select(Quiz).where(Quiz.lesson_id == lesson_id)
            )
        ).scalar_one_or_none()
        if existing_quiz:
            print(f"Quiz already exists for lesson {lesson_id}.")
            await _update_background_job(
                quiz_service.session,
                background_job_id,
                BackgroundJobUpdate(status=BackgroundJobStatus.COMPLETED),
            )
            return

        if not lesson.content:
            print(f"Lesson content is empty for {lesson_id}, cannot generate quiz.")
            await _update_background_job(
                quiz_service.session,
                background_job_id,
                BackgroundJobUpdate(
                    status=BackgroundJobStatus.FAILED,
                    error_message=f"Lesson content is empty for {lesson_id}",
                ),
            )
            return

        print(f"Generating quiz for lesson {lesson_id}...")
        await quiz_service.generate_and_save_quiz(
            lesson=lesson,
            question_count=question_count,
        )
        print(f"Quiz generated and saved for lesson {lesson_id}")

        await notification_service.create_notification(
            notification_data=NotificationCreate(
                user_id=user_id,
                title="Quiz Ready",
                message=f"The quiz for '{lesson.title}' is now ready.",
                type=NotificationType.INFO,
                data={
                    "lesson_id": lesson_id,
                    "quiz_ready": "true",
                },
            )
        )
        await _update_background_job(
            quiz_service.session,
            background_job_id,
            BackgroundJobUpdate(status=BackgroundJobStatus.COMPLETED),
        )
    except Exception as e:
        traceback.print_exc()
        error_msg = f"Failed to generate quiz for lesson {lesson_id}: {str(e)}"
        print(error_msg)
        await _update_background_job(
            quiz_service.session,
            background_job_id,
            BackgroundJobUpdate(
                status=BackgroundJobStatus.FAILED,
                error_message=error_msg,
            ),
        )
        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=error_msg,
                data={
                    "lesson_id": lesson_id,
                    "user_id": user_id,
                    "error": str(e),
                    "stacktrace": traceback.format_exc(),
                },
            )
        )
