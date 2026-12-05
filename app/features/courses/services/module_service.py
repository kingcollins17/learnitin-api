"""Module business logic and service layer."""

from datetime import datetime, timezone
from typing import Optional
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.common.service import Commitable
from app.core.models import ProgressStatus, UserCourse
from app.core.models.lesson import Lesson, UserLesson
from app.core.models.module import Module, UserModule


class ModuleService(Commitable):
    """Service for module and user module progress operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def _get_user_module(
        self, user_id: int, module_id: int
    ) -> Optional[UserModule]:
        result = await self.session.execute(
            select(UserModule).where(
                col(UserModule.user_id) == user_id,
                col(UserModule.module_id) == module_id,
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

    async def check_and_complete_module(self, user_id: int, module_id: int) -> bool:
        """Check if all lessons in a module are completed and mark module as completed."""
        lessons = list(
            (
                await self.session.execute(
                    select(Lesson).where(col(Lesson.module_id) == module_id)
                )
            )
            .scalars()
            .all()
        )
        if not lessons:
            return True

        user_lessons = list(
            (
                await self.session.execute(
                    select(UserLesson).where(
                        col(UserLesson.user_id) == user_id,
                        col(UserLesson.module_id) == module_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        completed_lesson_ids = {
            ul.lesson_id for ul in user_lessons if ul.status == ProgressStatus.COMPLETED
        }

        if all(l.id in completed_lesson_ids for l in lessons):
            user_module = await self._get_user_module(user_id, module_id)
            if user_module and user_module.status != ProgressStatus.COMPLETED:
                user_module.status = ProgressStatus.COMPLETED
                user_module.updated_at = datetime.now(timezone.utc)
                self.session.add(user_module)
                await self.session.flush()

                user_course = await self._get_user_course(
                    user_id, user_module.course_id
                )
                if user_course:
                    user_course.completed_modules += 1
                    all_course_modules = list(
                        (
                            await self.session.execute(
                                select(Module).where(
                                    col(Module.course_id) == user_module.course_id
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if user_course.completed_modules >= len(all_course_modules):
                        user_course.status = ProgressStatus.COMPLETED
                    user_course.updated_at = datetime.now(timezone.utc)
                    self.session.add(user_course)
                    await self.session.flush()
            return True

        return False

    async def start_module(
        self, user_id: int, module_id: int, course_id: int
    ) -> UserModule:
        """Start a module for a user."""
        existing = await self._get_user_module(user_id, module_id)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User has already started this module",
            )

        current_module = await self.session.get(Module, module_id)
        if not current_module:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Module not found",
            )

        prev_result = await self.session.execute(
            select(Module)
            .where(
                col(Module.course_id) == course_id,
                col(Module.order) < current_module.order,
            )
            .order_by(col(Module.order).desc())
            .limit(1)
        )
        previous_module = prev_result.scalar_one_or_none()

        if previous_module:
            assert previous_module.id is not None
            user_previous_module = await self._get_user_module(
                user_id=user_id, module_id=previous_module.id
            )
            if (
                not user_previous_module
                or user_previous_module.status != ProgressStatus.COMPLETED
            ):
                is_actually_completed = await self.check_and_complete_module(
                    user_id, previous_module.id
                )
                if not is_actually_completed:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"You must complete the previous module '{previous_module.title}' before starting this one.",
                    )

        user_module = UserModule(
            user_id=user_id,
            module_id=module_id,
            course_id=course_id,
            status=ProgressStatus.IN_PROGRESS,
        )
        self.session.add(user_module)
        await self.session.flush()
        await self.session.refresh(user_module)

        user_course = await self._get_user_course(user_id, course_id)
        if user_course:
            user_course.current_module_id = module_id
            user_course.updated_at = datetime.now(timezone.utc)
            self.session.add(user_course)
            await self.session.flush()

        return user_module
