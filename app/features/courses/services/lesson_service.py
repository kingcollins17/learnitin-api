"""Service for managing lessons and user lesson progress."""

import asyncio
import traceback
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.common.config import Settings
from app.common.events import LogEvent, LogLevel, event_bus
from app.common.service import Commitable
from app.core.models import ProgressStatus, UserCourse
from app.core.models.lesson import Lesson, LessonAudio, UserLesson
from app.core.models.module import UserModule
from app.features.courses.schemas.lesson import CompleteLessonResult, UserLessonResponse
from app.features.courses.services.lecture_conversion_service import LectureConversionService
from app.features.courses.services.module_service import ModuleService
from app.services.audio_conversion_service import AudioConversionService
from app.services.audio_generation_service import AudioGenerationService
from app.services.deepgram_audio_service import DeepgramAudioService
from app.services.storage_service import StorageService


class LessonService(Commitable):
    """Service for lesson and user lesson progress business logic."""

    def __init__(
        self,
        session: AsyncSession,
        lecture_service: LectureConversionService,
        audio_gen_service: AudioGenerationService,
        deepgram_audio_service: DeepgramAudioService,
        storage_service: StorageService,
        audio_conversion_service: AudioConversionService,
        settings: Settings,
        module_service: Optional[ModuleService] = None,
    ):
        self.session = session
        self.lecture_service = lecture_service
        self.audio_gen_service = audio_gen_service
        self.deepgram_audio_service = deepgram_audio_service
        self.settings = settings
        self.storage_service = storage_service
        self.audio_conversion_service = audio_conversion_service
        self.module_service = module_service or ModuleService(session)

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def _get_user_lesson(
        self, user_id: int, lesson_id: int
    ) -> Optional[UserLesson]:
        result = await self.session.execute(
            select(UserLesson).where(
                col(UserLesson.user_id) == user_id,
                col(UserLesson.lesson_id) == lesson_id,
            )
        )
        return result.scalar_one_or_none()

    async def _get_user_course(
        self, user_id: int, course_id: int
    ) -> Optional[UserCourse]:
        result = await self.session.execute(
            select(UserCourse).where(
                col(UserCourse.user_id) == user_id,
                col(UserCourse.course_id) == course_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_lesson_by_id(self, lesson_id: int) -> Optional[Lesson]:
        """Get lesson by ID."""
        return await self.session.get(Lesson, lesson_id)

    async def get_audios_by_lesson_id(self, lesson_id: int) -> List[LessonAudio]:
        """Get all audios for a lesson."""
        result = await self.session.execute(
            select(LessonAudio)
            .where(col(LessonAudio.lesson_id) == lesson_id)
            .order_by(col(LessonAudio.order))
        )
        return list(result.scalars().all())

    async def get_lesson_audios(
        self, user_id: int, lesson_id: int
    ) -> List[LessonAudio]:
        """
        Get all audios for a lesson, restricted by user access.

        Access is granted only if:
        1. User has a UserLesson record
        2. Audio is unlocked for that user (is_audio_unlocked = True)
        """
        user_lesson = await self._get_user_lesson(user_id, lesson_id)

        if not user_lesson:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You have not started this lesson yet.",
            )

        if not user_lesson.is_audio_unlocked:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Audio is locked for this lesson. Please unlock it first.",
            )

        return await self.get_audios_by_lesson_id(lesson_id)

    async def _process_part(
        self, part, lesson_id: int, provider: str = "google"
    ) -> Optional[LessonAudio]:
        for attempt in range(2):
            try:
                if provider.lower() == "deepgram":
                    audio_bytes = await self.deepgram_audio_service.generate_audio(
                        text=part.script
                    )
                else:
                    audio_bytes = await self.audio_gen_service.generate_audio_mp3(
                        text=part.script, sample_rate=24000, bitrate="128k"
                    )

                if not self.audio_conversion_service.validate_audio_bytes(audio_bytes):
                    raise ValueError(
                        f"Generated audio for part {part.order} ('{part.title}') is invalid, empty or corrupted."
                    )

                audio_url = await asyncio.to_thread(
                    self.storage_service.upload_audio,
                    audio_data=audio_bytes,
                    folder=f"Audio/lesson_audio/{lesson_id}",
                )

                return LessonAudio(
                    lesson_id=lesson_id,
                    title=part.title,
                    script=part.script,
                    audio_url=audio_url,
                    order=part.order,
                )
            except Exception as e:
                if attempt == 0:
                    print(
                        f"↻ Retrying audio generation for part {part.order} due to error: {e}"
                    )
                    await asyncio.sleep(1)
                else:
                    print(
                        f"✗ Failed to generate audio for part {part.order} after retry: {e}"
                    )
                    await event_bus.dispatch(
                        LogEvent(
                            level=LogLevel.ERROR,
                            message=f"Error generating audio for lesson {lesson_id} (part {part.order}): {str(e)}",
                            data={
                                "lesson_id": lesson_id,
                                "part_order": part.order,
                                "part_title": part.title,
                                "error": str(e),
                                "stacktrace": traceback.format_exc(),
                            },
                        )
                    )
                    raise

    async def generate_audio_from_content(
        self,
        lesson_id: int,
        provider: Optional[str] = None,
    ) -> List[LessonAudio]:
        """
        Generate audio from lesson content in multiple parts.
        """
        lesson = await self.get_lesson_by_id(lesson_id)
        if not lesson or not lesson.content:
            return []

        if not provider:
            provider = self.settings.DEFAULT_AUDIO_PROVIDER

        try:
            print(f"Audio provider - {provider}")
            lecture_parts = await self.lecture_service.generate_lecture_parts(
                lesson.content,
                max_parts=4,
                provider=provider,
            )
            for idx, part in enumerate(lecture_parts):
                print(
                    f"Part {idx + 1} '{part.title}' length: {len(part.script)} characters"
                )
        except Exception as e:
            await event_bus.dispatch(
                LogEvent(
                    level=LogLevel.ERROR,
                    message=f"Error generating lecture parts for lesson {lesson_id}: {str(e)}",
                    data={
                        "lesson_id": lesson_id,
                        "error": str(e),
                        "stacktrace": traceback.format_exc(),
                    },
                )
            )
            raise

        if not lecture_parts:
            return []

        tasks = [
            self._process_part(part, lesson_id, provider=provider)
            for part in lecture_parts
        ]
        results = await asyncio.gather(*tasks)

        created_audios: List[LessonAudio] = []
        for result in results:
            if result:
                self.session.add(result)
                await self.session.flush()
                await self.session.refresh(result)
                created_audios.append(result)

                script_text = result.script or ""
                print(
                    f"✓ Generated and saved audio part {result.order}: {result.title} ({len(script_text.split())} words)"
                )

        if created_audios:
            await self.session.commit()

        print(f"Generated {len(created_audios)} audio parts for lesson {lesson_id}")
        return created_audios

    async def start_lesson(
        self,
        user_id: int,
        lesson_id: int,
        module_id: int,
        course_id: int,
    ) -> UserLesson:
        """Start a lesson for a user (create or unlock UserLesson record)."""
        existing = await self._get_user_lesson(user_id, lesson_id)

        if existing:
            if (
                not existing.is_lesson_unlocked
                or not existing.is_audio_unlocked
                or not existing.is_quiz_unlocked
            ):
                existing.is_lesson_unlocked = True
                existing.is_audio_unlocked = True
                existing.is_quiz_unlocked = True
                existing.updated_at = datetime.now(timezone.utc)
                self.session.add(existing)
                await self.session.flush()
                await self.session.refresh(existing)
            return existing

        user_module = (
            await self.session.execute(
                select(UserModule).where(
                    col(UserModule.user_id) == user_id,
                    col(UserModule.module_id) == module_id,
                )
            )
        ).scalar_one_or_none()
        if not user_module:
            await self.module_service.start_module(
                user_id=user_id, module_id=module_id, course_id=course_id
            )

        current_lesson = await self.session.get(Lesson, lesson_id)
        if not current_lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lesson not found",
            )

        previous_lesson = (
            await self.session.execute(
                select(Lesson)
                .where(
                    col(Lesson.module_id) == module_id,
                    col(Lesson.order) < current_lesson.order,
                )
                .order_by(col(Lesson.order).desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if previous_lesson:
            assert previous_lesson.id is not None
            user_previous_lesson = await self._get_user_lesson(
                user_id=user_id,
                lesson_id=previous_lesson.id,
            )
            if (
                not user_previous_lesson
                or user_previous_lesson.status != ProgressStatus.COMPLETED
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"You must complete the previous lesson '{previous_lesson.title}' before starting this one.",
                )

        user_lesson = UserLesson(
            user_id=user_id,
            lesson_id=lesson_id,
            module_id=module_id,
            course_id=course_id,
            status=ProgressStatus.IN_PROGRESS,
            is_lesson_unlocked=True,
            is_audio_unlocked=True,
            is_quiz_unlocked=True,
        )
        self.session.add(user_lesson)
        await self.session.flush()
        await self.session.refresh(user_lesson)

        user_course = await self._get_user_course(user_id, course_id)
        if user_course:
            user_course.current_lesson_id = lesson_id
            user_course.current_module_id = module_id
            user_course.updated_at = datetime.now(timezone.utc)
            self.session.add(user_course)
            await self.session.flush()

        return user_lesson

    async def get_by_user_and_lesson(
        self, user_id: int, lesson_id: int
    ) -> Optional[UserLesson]:
        """Get user lesson record without raising exception."""
        return await self._get_user_lesson(user_id, lesson_id)

    async def is_user_enrolled(self, user_id: int, course_id: int) -> bool:
        """Check if user is enrolled in a course."""
        user_course = await self._get_user_course(user_id, course_id)
        return user_course is not None

    async def get_user_lessons_by_module(
        self, user_id: int, module_id: int
    ) -> List[UserLesson]:
        """Get all user lessons for a specific module."""
        result = await self.session.execute(
            select(UserLesson).where(
                col(UserLesson.user_id) == user_id,
                col(UserLesson.module_id) == module_id,
            )
        )
        return list(result.scalars().all())

    async def get_user_lessons_by_course(
        self, user_id: int, course_id: int
    ) -> List[UserLesson]:
        """Get all user lessons for a specific course."""
        result = await self.session.execute(
            select(UserLesson).where(
                col(UserLesson.user_id) == user_id,
                col(UserLesson.course_id) == course_id,
            )
        )
        return list(result.scalars().all())

    async def get_user_lesson(
        self, user_id: int, lesson_id: int
    ) -> Optional[UserLesson]:
        """Get user lesson by lesson ID, raising 404 if not found."""
        user_lesson = await self._get_user_lesson(user_id, lesson_id)
        if not user_lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User lesson not found",
            )
        return user_lesson

    async def update_user_lesson(
        self, user_id: int, lesson_id: int, update_data: dict
    ) -> UserLesson:
        """Update user lesson progress."""
        user_lesson = await self._get_user_lesson(user_id, lesson_id)
        if not user_lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User lesson not found",
            )

        for field, value in update_data.items():
            if value is not None and hasattr(user_lesson, field):
                setattr(user_lesson, field, value)

        user_lesson.updated_at = datetime.now(timezone.utc)
        self.session.add(user_lesson)
        await self.session.flush()
        await self.session.refresh(user_lesson)
        return user_lesson

    async def complete_quiz(self, user_id: int, lesson_id: int) -> UserLesson:
        """Mark quiz as completed for a lesson."""
        return await self.update_user_lesson(
            user_id=user_id,
            lesson_id=lesson_id,
            update_data={"is_quiz_completed": True},
        )

    async def complete_lesson(
        self, user_id: int, lesson_id: int
    ) -> CompleteLessonResult:
        """Mark a lesson as completed for a user."""
        lesson = await self.session.get(Lesson, lesson_id)
        if not lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lesson not found",
            )

        existing_user_lesson = await self._get_user_lesson(
            user_id=user_id, lesson_id=lesson_id
        )
        is_already_completed = (
            existing_user_lesson.status == ProgressStatus.COMPLETED
            if existing_user_lesson
            else False
        )

        user_lesson = await self.update_user_lesson(
            user_id=user_id,
            lesson_id=lesson_id,
            update_data={"status": ProgressStatus.COMPLETED},
        )

        has_completed_module = await self.module_service.check_and_complete_module(
            user_id=user_id, module_id=lesson.module_id
        )

        user_course = await self._get_user_course(
            user_id=user_id, course_id=lesson.course_id
        )

        if user_course and not is_already_completed:
            user_course.completed_lessons += 1
            user_course.updated_at = datetime.now(timezone.utc)
            self.session.add(user_course)
            await self.session.flush()

        has_completed_course = (
            user_course.status == ProgressStatus.COMPLETED if user_course else False
        )

        return CompleteLessonResult(
            user_lesson=UserLessonResponse.model_validate(user_lesson),
            has_completed_module=has_completed_module,
            has_completed_course=has_completed_course,
        )
