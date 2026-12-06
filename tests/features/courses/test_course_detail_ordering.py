from unittest.mock import MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Course, Lesson, Module
from app.features.courses.services.course_service import CourseService


@pytest.mark.asyncio
async def test_get_course_detail_sorts_modules_and_lessons_by_order(
    db_session: AsyncSession,
):
    """Course detail returns modules and lessons sorted by order regardless of insertion/update order."""
    course = Course(
        title="Ordering Test Course",
        description="Verify module and lesson ordering",
        level="beginner",
        duration="2 weeks",
        is_public=True,
    )
    db_session.add(course)
    await db_session.flush()

    # Insert modules out of order
    module_2 = Module(
        course_id=course.id,
        title="Module 2",
        module_slug="module-2",
        order=1,
    )
    module_1 = Module(
        course_id=course.id,
        title="Module 1",
        module_slug="module-1",
        order=0,
    )
    db_session.add_all([module_2, module_1])
    await db_session.flush()

    # Insert lessons out of order (order 1, 2, then 0)
    lesson_1 = Lesson(
        course_id=course.id,
        module_id=module_1.id,
        title="Lesson Order 1",
        order=1,
    )
    lesson_2 = Lesson(
        course_id=course.id,
        module_id=module_1.id,
        title="Lesson Order 2",
        order=2,
    )
    lesson_0 = Lesson(
        course_id=course.id,
        module_id=module_1.id,
        title="Lesson Order 0",
        order=0,
    )
    db_session.add_all([lesson_1, lesson_2, lesson_0])
    await db_session.commit()

    course_id = course.id

    # Expire session cache so selectinload queries the database fresh
    db_session.expire_all()

    service = CourseService(
        db_session,
        storage_service=MagicMock(),
        image_gen_service=MagicMock(),
    )
    detail = await service.get_course_detail(course_id)

    assert detail is not None
    assert [m.order for m in detail.modules] == [0, 1]
    assert [l.order for l in detail.modules[0].lessons] == [0, 1, 2]

