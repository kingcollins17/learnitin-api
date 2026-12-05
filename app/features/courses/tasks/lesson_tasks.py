import traceback
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.common.dependencies import (
    get_audio_conversion_service,
    get_audio_generation_service,
    get_deepgram_audio_service,
    get_langchain_service,
    get_settings,
    get_storage_service,
)
from app.common.events import (
    AudioReadyEvent,
    InAppEventType,
    LogEvent,
    LogLevel,
    NotificationInAppPushEvent,
    QuizGeneratedEvent,
    event_bus,
)
from app.core.models.background_job import BackgroundJob, BackgroundJobStatus
from app.core.models.course import Course
from app.core.models.credit import CreditTransactionType
from app.core.models.lesson import Lesson, LessonAudio
from app.core.models.module import Module
from app.core.models.notification import Notification, NotificationType
from app.core.models.quiz import Question, Quiz
from app.features.courses.services.lecture_conversion_service import LectureConversionService
from app.features.courses.services.lesson_generation_service import LessonGenerationService
from app.features.courses.services.lesson_service import LessonService
from app.features.courses.services.quiz_generation_service import QuizGenerationService
from app.features.credits.credit_service import CreditService


def _join_audio_urls(audios: List[LessonAudio]) -> Optional[str]:
    """Join non-empty audio URLs with a comma."""
    urls = [audio.audio_url for audio in audios if getattr(audio, "audio_url", None)]
    return ",".join(urls) if urls else None


async def _get_lesson(session: AsyncSession, lesson_id: int) -> Optional[Lesson]:
    """Fetch a lesson by ID."""
    return await session.get(Lesson, lesson_id)


async def _get_course_and_module(
    session: AsyncSession, course_id: int, module_id: int
) -> tuple[Optional[Course], Optional[Module]]:
    """Fetch course and module records by ID."""
    course = await session.get(Course, course_id)
    module = await session.get(Module, module_id)
    return course, module


async def _get_lesson_audios(session: AsyncSession, lesson_id: int) -> List[LessonAudio]:
    """Fetch ordered audio segments for a lesson."""
    result = await session.execute(
        select(LessonAudio)
        .where(col(LessonAudio.lesson_id) == lesson_id)
        .order_by(col(LessonAudio.order))
    )
    return list(result.scalars().all())


async def _get_quiz_by_lesson(session: AsyncSession, lesson_id: int) -> Optional[Quiz]:
    """Fetch an existing quiz for a lesson."""
    result = await session.execute(select(Quiz).where(Quiz.lesson_id == lesson_id))
    return result.scalar_one_or_none()


async def _save_lesson_content(
    session: AsyncSession, lesson: Lesson, content: str
) -> None:
    """Persist generated content onto a lesson."""
    lesson.content = content
    lesson.updated_at = datetime.now(timezone.utc)
    session.add(lesson)
    await session.commit()


async def _save_quiz(session: AsyncSession, lesson_id: int, quiz_data: Any) -> Quiz:
    """Persist a generated quiz and its questions, then dispatch QuizGeneratedEvent."""
    quiz = Quiz(
        lesson_id=lesson_id,
        duration=quiz_data.duration_seconds,
        passing_score=quiz_data.passing_score_ratio,
    )
    session.add(quiz)
    await session.flush()
    await session.refresh(quiz)

    assert quiz.id is not None
    for q_data in quiz_data.questions:
        session.add(
            Question(
                quiz_id=quiz.id,
                lesson_id=lesson_id,
                question=q_data.question,
                option_1=q_data.option_1,
                option_2=q_data.option_2,
                option_3=q_data.option_3,
                option_4=q_data.option_4,
                correct_option_index=q_data.correct_option_index,
                explanation=q_data.explanation,
            )
        )

    await session.commit()
    event_bus.dispatch(
        QuizGeneratedEvent(
            quiz_id=quiz.id,
            lesson_id=lesson_id,
            question_count=len(quiz_data.questions),
        )
    )
    return quiz


async def _update_background_job(
    session: AsyncSession,
    background_job_id: Optional[int],
    status: BackgroundJobStatus,
    result_url: Optional[str] = None,
    error_message: Optional[str] = None,
) -> None:
    """Update a BackgroundJob record directly in the database."""
    if background_job_id is None:
        return
    job = await session.get(BackgroundJob, background_job_id)
    if not job:
        return

    now_utc = datetime.now(timezone.utc)
    job.status = status
    if result_url is not None:
        job.result_url = result_url
    if error_message is not None:
        job.error_message = error_message

    if status == BackgroundJobStatus.IN_PROGRESS and job.started_at is None:
        job.started_at = now_utc
    if status in (BackgroundJobStatus.COMPLETED, BackgroundJobStatus.FAILED) and job.completed_at is None:
        job.completed_at = now_utc
    if status == BackgroundJobStatus.COMPLETED:
        job.progress = 100

    job.updated_at = now_utc
    session.add(job)
    await session.commit()


async def _spend_credits(
    session: AsyncSession,
    user_id: int,
    amount: int,
    transaction_type: CreditTransactionType,
    description: str,
    lesson_id: int,
) -> None:
    """Debit user credits for a completed generation task."""
    credit_service = CreditService(session)
    await credit_service.spend_credits(
        user_id=user_id,
        amount=amount,
        transaction_type=transaction_type,
        description=description,
        reference_id=str(lesson_id),
        reference_type="lesson",
    )
    await session.commit()


async def _create_notification(
    session: AsyncSession,
    user_id: int,
    title: str,
    message: str,
    data: Dict[str, Any],
) -> None:
    """Persist an in-app notification and dispatch push event."""
    notification = Notification(
        user_id=user_id,
        title=title,
        message=message,
        type=NotificationType.INFO,
        data=data,
    )
    session.add(notification)
    await session.commit()
    await session.refresh(notification)

    event_bus.dispatch(
        NotificationInAppPushEvent(
            user_id=notification.user_id,
            notification_id=notification.id,
            title=notification.title,
            message=notification.message,
            type=notification.type,
            in_app_event=data.get("in_app_event"),
            data=notification.data,
            created_at=notification.created_at.isoformat(),
        )
    )


def _build_lesson_service(session: AsyncSession) -> LessonService:
    """Construct a LessonService bound to the given session for audio pipeline execution."""
    ai_service = get_langchain_service()
    return LessonService(
        session=session,
        lecture_service=LectureConversionService(ai_service),
        audio_gen_service=get_audio_generation_service(),
        deepgram_audio_service=get_deepgram_audio_service(),
        storage_service=get_storage_service(),
        audio_conversion_service=get_audio_conversion_service(),
        settings=get_settings(),
    )


async def generate_audio_background(
    lesson_id: int,
    session: AsyncSession,
    user_id: Optional[int] = None,
    provider: Optional[str] = None,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate audio for a lesson.
    """
    try:
        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.IN_PROGRESS,
        )

        # 1. Get the lesson
        lesson = await _get_lesson(session, lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background audio generation.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.FAILED,
                error_message=f"Lesson {lesson_id} not found",
            )
            return

        # 2. Check if audio parts already exist
        existing_audios = await _get_lesson_audios(session, lesson_id)
        if existing_audios:
            print(
                f"Audio parts already exist for lesson {lesson_id} ({len(existing_audios)} parts)."
            )
            if user_id:
                await event_bus.dispatch(
                    AudioReadyEvent(
                        user_id=user_id,
                        lesson_id=lesson_id,
                        title=lesson.title,
                        count=len(existing_audios),
                    )
                )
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
                session,
                background_job_id,
                status=BackgroundJobStatus.COMPLETED,
                result_url=_join_audio_urls(existing_audios),
            )
            return

        if not lesson.content:
            print(f"Lesson content is empty for {lesson_id}, cannot generate audio.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.FAILED,
                error_message=f"Lesson content is empty for {lesson_id}",
            )
            return

        print(f"Generating audio for lesson {lesson_id} using {provider}...")
        lesson_service = _build_lesson_service(session)
        created_audios = await lesson_service.generate_audio_from_content(
            lesson_id, provider=provider
        )

        print(
            f"Audio generation completed for lesson {lesson_id}: {len(created_audios)} parts created"
        )

        if user_id:
            await _spend_credits(
                session=session,
                user_id=user_id,
                amount=lesson.audio_credit_cost,
                transaction_type=CreditTransactionType.AUDIO_GENERATION,
                description=f"Generated audio for lesson: {lesson.title}",
                lesson_id=lesson_id,
            )

        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.COMPLETED,
            result_url=_join_audio_urls(created_audios),
        )

        if user_id:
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
            session,
            background_job_id,
            status=BackgroundJobStatus.FAILED,
            error_message=error_msg,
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


async def generate_lesson_content_background(
    lesson_id: int,
    session: AsyncSession,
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
            session,
            background_job_id,
            status=BackgroundJobStatus.IN_PROGRESS,
        )

        # 1. Get the lesson
        lesson = await _get_lesson(session, lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background content generation.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.FAILED,
                error_message=f"Lesson {lesson_id} not found",
            )
            return

        # 2. Check if content already exists
        if lesson.content:
            print(f"Content already exists for lesson {lesson_id}.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.COMPLETED,
            )
            return

        # 3. Fetch course and module details for context
        course, module = await _get_course_and_module(session, course_id, module_id)
        if not course or not module:
            print(f"Course or Module not found for lesson {lesson_id}.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.FAILED,
                error_message=f"Course or Module not found for lesson {lesson_id}",
            )
            return

        print(f"Generating content for lesson {lesson_id}...")
        generation_service = LessonGenerationService(get_langchain_service())
        generated_content = await generation_service.generate_lesson_content(
            course=course,
            module=module,
            lesson=lesson,
        )

        await _save_lesson_content(session, lesson, generated_content)
        print(f"Content generated and saved for lesson {lesson_id}")

        await _spend_credits(
            session=session,
            user_id=user_id,
            amount=lesson.credit_cost,
            transaction_type=CreditTransactionType.LESSON_UNLOCK,
            description=f"Unlocked lesson content: {lesson.title}",
            lesson_id=lesson_id,
        )

        await _create_notification(
            session=session,
            user_id=user_id,
            title="Lesson Ready",
            message=f"The content for '{lesson.title}' is now ready.",
            data={
                "lesson_id": lesson_id,
                "lesson_ready": "true",
                "in_app_event": InAppEventType.LESSON_READY,
            },
        )
        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.COMPLETED,
        )

    except Exception as e:
        traceback.print_exc()
        error_msg = f"Failed to generate content for lesson {lesson_id}: {str(e)}"
        print(error_msg)
        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.FAILED,
            error_message=error_msg,
        )


async def generate_quiz_background(
    lesson_id: int,
    session: AsyncSession,
    user_id: int,
    question_count: int = 10,
    background_job_id: Optional[int] = None,
):
    """
    Background task to generate and save a quiz for a lesson.
    """
    try:
        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.IN_PROGRESS,
        )

        # 1. Get the lesson
        lesson = await _get_lesson(session, lesson_id)
        if not lesson:
            print(f"Lesson {lesson_id} not found during background quiz generation.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.FAILED,
                error_message=f"Lesson {lesson_id} not found",
            )
            return

        # 2. Check if quiz already exists
        existing_quiz = await _get_quiz_by_lesson(session, lesson_id)
        if existing_quiz:
            print(f"Quiz already exists for lesson {lesson_id}.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.COMPLETED,
            )
            return

        if not lesson.content:
            print(f"Lesson content is empty for {lesson_id}, cannot generate quiz.")
            await _update_background_job(
                session,
                background_job_id,
                status=BackgroundJobStatus.FAILED,
                error_message=f"Lesson content is empty for {lesson_id}",
            )
            return

        print(f"Generating quiz for lesson {lesson_id}...")
        quiz_generation_service = QuizGenerationService(get_langchain_service())
        quiz_data = await quiz_generation_service.generate_quiz(
            lesson=lesson,
            question_count=question_count,
        )
        await _save_quiz(session, lesson_id, quiz_data)
        print(f"Quiz generated and saved for lesson {lesson_id}")

        await _spend_credits(
            session=session,
            user_id=user_id,
            amount=lesson.quiz_credit_cost,
            transaction_type=CreditTransactionType.QUIZ_GENERATION,
            description=f"Generated quiz for lesson: {lesson.title}",
            lesson_id=lesson_id,
        )

        await _create_notification(
            session=session,
            user_id=user_id,
            title="Quiz Ready",
            message=f"The quiz for '{lesson.title}' is now ready.",
            data={
                "lesson_id": lesson_id,
                "quiz_ready": "true",
            },
        )
        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.COMPLETED,
        )
    except Exception as e:
        traceback.print_exc()
        error_msg = f"Failed to generate quiz for lesson {lesson_id}: {str(e)}"
        print(error_msg)
        await _update_background_job(
            session,
            background_job_id,
            status=BackgroundJobStatus.FAILED,
            error_message=error_msg,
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
