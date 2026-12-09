"""Course business logic and service layer."""

from app.common.config import settings
from app.services.storage_service import StorageService

from fastapi import HTTPException, status
from typing import List, Optional, TypeVar
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlmodel import col, select
from app.features.courses.schemas.course import (
    CourseOutline,
    CourseResponse,
    CourseDetailResponse,
    UserCourseResponse,
)
from app.core.models import (
    Course,
    UserCourse,
    LearningPace,
    CourseLevel,
    Category,
    SubCategory,
    ProgressStatus,
)
from app.core.models.module import Module, UserModule
from app.core.models.lesson import Lesson, UserLesson
from datetime import datetime, timezone
from app.features.courses.services.review_service import get_cached_summary
from app.features.courses.schemas.review import ReviewSummary
from app.common.events import event_bus, CourseEnrolledEvent
import json
import re
import uuid
from app.services.cloudflare_image_gen import CloudFlareImageGen
from app.common.service import Commitable


T = TypeVar("T", bound=CourseResponse)


class CourseService(Commitable):
    """Service for course business logic."""

    def __init__(
        self,
        session: AsyncSession,
        storage_service: StorageService,
        image_gen_service: CloudFlareImageGen,
    ):
        self.session = session
        self.storage_service = storage_service
        self.image_gen_service = image_gen_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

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

    async def _adjust_category_popularity(self, category_id: Optional[int], adjustment: float) -> None:
        """Adjust the popularity score of a category."""
        if not category_id:
            return
        category = await self.session.get(Category, category_id)
        if category:
            category.popularity_score = max(0.0, category.popularity_score + adjustment)
            self.session.add(category)
            await self.session.flush()

    async def _adjust_subcategory_popularity(self, subcategory_id: Optional[int], adjustment: float) -> None:
        """Adjust the popularity score of a subcategory."""
        if not subcategory_id:
            return
        subcategory = await self.session.get(SubCategory, subcategory_id)
        if subcategory:
            subcategory.popularity_score = max(0.0, subcategory.popularity_score + adjustment)
            self.session.add(subcategory)
            await self.session.flush()

    async def create_course(
        self,
        user_id: int,
        course_data: CourseOutline,
        category_id: Optional[int] = None,
        sub_category_id: Optional[int] = None,
        is_public: bool = False,
    ) -> CourseResponse:
        """
        Create a new course from a course outline.

        Args:
            user_id: ID of the user creating the course
            course_data: Course outline containing modules and lessons
            category_id: Optional category ID to assign
            sub_category_id: Optional sub-category ID to assign
            is_public: Whether the course should be public (default: False)

        Returns:
            Created Course object
        """
        # 1. Create Course
        course = Course(
            user_id=user_id,
            title=course_data.title,
            description=course_data.description,
            duration=course_data.duration,
            is_public=is_public,
            learning_pace=LearningPace.BALANCED,  # Default values
            level=course_data.level,
            category_id=category_id,
            sub_category_id=sub_category_id,
        )

        self.session.add(course)
        await self.session.flush()
        await self.session.refresh(course)

        # Generate Course Image
        if course.id and settings.STORAGE_AVAILABLE:
            await self.generate_course_image(course.id)

        # 2. Create Modules and Lessons
        for i, module_data in enumerate(course_data.outline):
            # Create Module
            slug = self._create_slug(module_data.title)
            module = Module(
                course_id=course.id,
                title=module_data.title,
                description=module_data.description,
                module_slug=f"{slug}-{i+1}",  # Ensure uniqueness with index
                objectives=json.dumps(
                    module_data.objectives if module_data.objectives else []
                ),
                order=i,
            )
            self.session.add(module)
            await self.session.flush()
            await self.session.refresh(module)

            # Create Lessons for this Module
            for j, lesson_data in enumerate(module_data.lessons):
                lesson = Lesson(
                    course_id=course.id,
                    module_id=module.id,
                    title=lesson_data.title,
                    description=f"Duration: {lesson_data.duration}",
                    objectives=json.dumps(lesson_data.objectives),
                    order=j,
                    credit_cost=lesson_data.credit_cost,
                    audio_credit_cost=lesson_data.audio_credit_cost,
                    quiz_credit_cost=lesson_data.quiz_credit_cost,
                )
                self.session.add(lesson)
                await self.session.flush()

        if course.is_public and course.category_id:
            await self._adjust_category_popularity(course.category_id, 1.0)

        if course.sub_category_id:
            await self._adjust_subcategory_popularity(course.sub_category_id, 1.0)

        return CourseResponse.model_validate(course)

    async def generate_course_image(self, course_id: int) -> Optional[str]:
        """
        Generate, upload and update a course with an image.

        Args:
            course_id: ID of the course to update

        Returns:
            The generated image URL or None if failed
        """
        try:
            # Exit if storage is not available
            if not settings.STORAGE_AVAILABLE: return
            # Fetch course from database
            course = await self.session.get(Course, course_id)
            if not course:
                print(f"Course not found for image generation: {course_id}")
                return None

            # prompt = f"Abstract, modern, high quality cover image for an online course titled '{course.title}'. Context: {course.description[:200] if course.description else ''}"
            prompt = (
                "Abstract modern 3D geometric sculpture, smooth flowing organic shapes, "
                "translucent frosted glass and matte pastel surfaces, soft studio lighting, "
                "gentle shadows, vibrant gradient color palette, minimalist contemporary "
                "digital artwork, clean uncluttered composition, high resolution render"
            )
            print(f"Generating course image with prompt: {prompt}")

            image_bytes = await self.image_gen_service.generate_image(prompt)

            if image_bytes:
                filename = f"Image/courses/{course.user_id}/{uuid.uuid4()}.png"
                # Upload to storage
                image_url = self.storage_service.upload_bytes(
                    data=image_bytes,
                    destination_path=filename,
                    content_type="image/png",
                )
                course.image_url = image_url

                # Update the course in the database
                self.session.add(course)
                await self.session.flush()

                print(f"Course image generated and uploaded to: {image_url}")
                return image_url
        except Exception as e:
            print(f"Failed to generate course image: {e}")

        return None

    async def enroll_course(
        self,
        user_id: int,
        course_id: int,
    ) -> UserCourseResponse:
        """
        Enroll a user in a course.

        Args:
            user_id: ID of the user to enroll
            course_id: ID of the course to enroll in
            usage_service: Optional service to increment usage
            subscription: Optional subscription to track usage for

        Returns:
            Created UserCourse object

        Raises:
            HTTPException: If user is already enrolled
        """
        # Check if already enrolled
        existing_enrollment = await self._get_user_course(
            user_id=user_id, course_id=course_id
        )

        if existing_enrollment:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is already enrolled in this course",
            )

        # Fetch total lessons for the course
        lessons = list(
            (
                await self.session.execute(
                    select(Lesson).where(col(Lesson.course_id) == course_id).limit(9999)
                )
            )
            .scalars()
            .all()
        )
        total_lessons = len(lessons)

        # Create enrollment
        user_course = UserCourse(
            user_id=user_id,
            course_id=course_id,
            total_lessons=total_lessons,
            completed_lessons=0
        )
        self.session.add(user_course)
        await self.session.flush()
        await self.session.refresh(user_course)

        # Increment total_enrollees
        course = await self.session.get(Course, course_id)
        if course:
            course.total_enrollees += 1
            self.session.add(course)
            await self.session.flush()
            if course.is_public and course.category_id:
                await self._adjust_category_popularity(course.category_id, 0.1)



        # Emit course enrolled event
        assert user_course.id
        event_bus.dispatch(CourseEnrolledEvent(user_id=user_id, course_id=course_id))

        # Reload with details for response (ensures total_modules property works)
        user_course_with_details = (
            (
                await self.session.execute(
                    select(UserCourse)
                    .where(col(UserCourse.id) == user_course.id)
                    .options(
                        selectinload(UserCourse.course).selectinload(Course.category),  # type: ignore
                        selectinload(UserCourse.course).selectinload(Course.sub_category),  # type: ignore
                        selectinload(UserCourse.course).selectinload(Course.modules),  # type: ignore
                    )
                )
            ).scalar_one_or_none()
        )
        if not user_course_with_details:
            # Fallback to the created instance if reload fails (should not happen)
            return UserCourseResponse.model_validate(user_course)

        return UserCourseResponse.model_validate(user_course_with_details)

    async def unenroll_course(self, user_id: int, course_id: int) -> None:
        """
        Unenroll a user from a course.

        Deletes the UserCourse record and all associated UserModules and UserLessons.
        Decrements the course enrollees count.
        """
        user_course = await self._get_user_course(
            user_id=user_id, course_id=course_id
        )

        if not user_course:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is not enrolled in this course",
            )

        user_lessons = list(
            (
                await self.session.execute(
                    select(UserLesson).where(
                        col(UserLesson.user_id) == user_id,
                        col(UserLesson.course_id) == course_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        for ul in user_lessons:
            await self.session.delete(ul)

        user_modules = list(
            (
                await self.session.execute(
                    select(UserModule).where(
                        col(UserModule.user_id) == user_id,
                        col(UserModule.course_id) == course_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        for um in user_modules:
            await self.session.delete(um)

        await self.session.delete(user_course)

        course = await self.session.get(Course, course_id)
        if course:
            course.total_enrollees = max(0, course.total_enrollees - 1)
            self.session.add(course)
            await self.session.flush()
            if course.is_public and course.category_id:
                await self._adjust_category_popularity(course.category_id, -0.1)

    def _create_slug(self, text: str) -> str:
        """Create a URL-friendly slug from text."""
        text = text.lower()
        text = re.sub(r"[^a-z0-9\s-]", "", text)
        text = re.sub(r"\s+", "-", text)
        return text

    async def get_courses(
        self,
        page: int = 1,
        per_page: int = 10,
        is_public: Optional[bool] = None,
        level: Optional[str] = None,
        category_id: Optional[int] = None,
        sub_category_id: Optional[int] = None,
        min_enrollees: Optional[int] = None,
        search: Optional[str] = None,
        sort_by_popularity: bool = False,
    ) -> List[CourseResponse]:
        """
        Get all courses with pagination and filters.

        Args:
            page: Page number (1-indexed)
            per_page: Number of items per page
            is_public: Filter by public/private courses
            level: Filter by course level
            category_id: Filter by category ID
            sub_category_id: Filter by sub-category ID
            min_enrollees: Filter by minimum number of enrollees
            sort_by_popularity: Sort by popularity score (default: False)

        Returns:
            List of courses matching the filters
        """
        skip = (page - 1) * per_page
        query = select(Course).options(
            selectinload(Course.category), selectinload(Course.sub_category)  # type: ignore
        )
        if is_public is not None:
            query = query.where(Course.is_public == is_public)
        if level is not None:
            query = query.where(Course.level == level)
        if min_enrollees is not None:
            query = query.where(Course.total_enrollees >= min_enrollees)
        if category_id is not None:
            query = query.where(Course.category_id == category_id)
        if sub_category_id is not None:
            query = query.where(Course.sub_category_id == sub_category_id)
        if search:
            query = query.where(col(Course.title).contains(search))
        if sort_by_popularity:
            query = query.order_by(col(Course.popularity_score).desc(), col(Course.total_enrollees).desc())
        else:
            query = query.order_by(col(Course.total_enrollees).desc())
        courses = list((await self.session.execute(query.offset(skip).limit(per_page))).scalars().all())
        course_responses = [CourseResponse.model_validate(course) for course in courses]
        return await self._attach_review_summaries(course_responses)

    async def get_course_detail(self, course_id: int) -> Optional[CourseDetailResponse]:
        """
        Get course detail with all modules and lessons.

        Args:
            course_id: ID of the course

        Returns:
            Course with modules and lessons, or None if not found
        """
        course = (
            await self.session.execute(
                select(Course)
                .where(Course.id == course_id)
                .options(
                    selectinload(Course.modules).selectinload(Module.lessons),  # type: ignore
                    selectinload(Course.category),  # type: ignore
                    selectinload(Course.sub_category),  # type: ignore
                )
            )
        ).scalar_one_or_none()
        if course:
            response = CourseDetailResponse.model_validate(course)
            if response.modules:
                response.modules.sort(key=lambda m: (m.order or 0, m.id or 0))
                for module in response.modules:
                    if module.lessons:
                        module.lessons.sort(key=lambda l: (l.order or 0, l.id or 0))
            return await self._attach_review_summary(response)
        return None

    async def get_user_courses(
        self,
        user_id: int,
        page: int = 1,
        per_page: int = 10,
        search: Optional[str] = None,
        level: Optional[str] = None,
        status: Optional[ProgressStatus] = None,
    ) -> List[UserCourseResponse]:
        """
        Get all courses enrolled by a user.

        Args:
            user_id: ID of the user
            page: Page number (1-indexed)
            per_page: Number of items per page

        Returns:
            List of user courses with course details
        """
        skip = (page - 1) * per_page
        uc_query = (
            select(UserCourse)
            .where(UserCourse.user_id == user_id)
            .options(
                selectinload(UserCourse.course).selectinload(Course.category),  # type: ignore
                selectinload(UserCourse.course).selectinload(Course.sub_category),  # type: ignore
                selectinload(UserCourse.course).selectinload(Course.modules),  # type: ignore
            )
        )
        if search:
            uc_query = uc_query.join(Course).where(col(Course.title).contains(search))
        if level:
            if not search:
                uc_query = uc_query.join(Course)
            uc_query = uc_query.where(Course.level == level)
        if status is not None:
            uc_query = uc_query.where(UserCourse.status == status)
        uc_query = uc_query.order_by(
            col(UserCourse.updated_at).desc(), col(UserCourse.created_at).desc()
        ).offset(skip).limit(per_page)
        user_courses = list((await self.session.execute(uc_query)).scalars().all())

        responses = [UserCourseResponse.model_validate(uc) for uc in user_courses]

        for resp in responses:
            if resp.course:
                await self._attach_review_summary(resp.course)
        return responses

    async def get_user_course_detail(
        self, user_id: int, course_id: int
    ) -> Optional[UserCourseResponse]:
        """
        Get user course detail.

        Args:
            user_id: ID of the user
            course_id: ID of the course

        Returns:
            UserCourse with course details, or None if not found

        Raises:
            HTTPException: If user course not found or doesn't belong to user
        """
        user_course = (
            await self.session.execute(
                select(UserCourse)
                .where(UserCourse.user_id == user_id, UserCourse.course_id == course_id)
                .options(
                    selectinload(UserCourse.course).selectinload(Course.category),  # type: ignore
                    selectinload(UserCourse.course).selectinload(Course.sub_category),  # type: ignore
                    selectinload(UserCourse.course).selectinload(Course.modules),  # type: ignore
                )
            )
        ).scalar_one_or_none()

        if not user_course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User course not found",
            )

        response = UserCourseResponse.model_validate(user_course)
        if response.course:
            await self._attach_review_summary(response.course)

        return response

    async def _attach_review_summary(self, course: T) -> T:
        """Helper to attach a review summary to a single course response."""
        if course.id:
            summary = await get_cached_summary(course.id, self.session)
            if summary:
                course.review_summary = ReviewSummary.model_validate(summary)
        return course

    async def _attach_review_summaries(self, courses: List[T]) -> List[T]:
        """Helper to attach review summaries to a list of course responses."""
        for course in courses:
            await self._attach_review_summary(course)
        return courses

    async def update_course(
        self, user_id: int, course_id: int, course_update: dict, is_admin: bool = False
    ) -> CourseResponse:
        """
        Update a course.

        Args:
            user_id: ID of the user attempting to update
            course_id: ID of the course to update
            course_update: Dictionary of fields to update
            is_admin: Whether the user is an admin

        Returns:
            Updated Course object

        Raises:
            HTTPException: If course not found or user is not the creator
        """
        course = await self.session.get(Course, course_id)

        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course not found",
            )

        # Only the course creator or an admin can update it
        if not is_admin and course.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to update this course",
            )

        # Non-admins cannot update popularity_score or total_enrollees
        if not is_admin:
            course_update.pop("popularity_score", None)
            course_update.pop("total_enrollees", None)

        # Update only provided fields
        old_is_public = course.is_public
        old_category_id = course.category_id
        old_subcategory_id = course.sub_category_id

        for field, value in course_update.items():
            if value is not None and hasattr(course, field):
                setattr(course, field, value)

        # Update timestamp
        course.updated_at = datetime.now(timezone.utc)

        new_is_public = course.is_public
        new_category_id = course.category_id
        new_subcategory_id = course.sub_category_id

        # Adjust popularity score if is_public or category_id changes
        if old_is_public and new_is_public and old_category_id != new_category_id:
            await self._adjust_category_popularity(old_category_id, -1.0)
            await self._adjust_category_popularity(new_category_id, 1.0)
        elif not old_is_public and new_is_public:
            await self._adjust_category_popularity(new_category_id, 1.0)
        elif old_is_public and not new_is_public:
            await self._adjust_category_popularity(old_category_id, -1.0)

        # Adjust subcategory popularity score if sub_category_id changes
        if old_subcategory_id != new_subcategory_id:
            await self._adjust_subcategory_popularity(old_subcategory_id, -1.0)
            await self._adjust_subcategory_popularity(new_subcategory_id, 1.0)

        self.session.add(course)
        await self.session.flush()
        await self.session.refresh(course)
        updated_course = course
        return CourseResponse.model_validate(updated_course)

    async def unpublish_course(self, user_id: int, course_id: int) -> CourseResponse:
        """
        Unpublish a course.

        Args:
            user_id: ID of the user attempting to unpublish
            course_id: ID of the course to unpublish

        Returns:
            Updated Course object

        Raises:
            HTTPException: If course not found, user is not the creator, or course has more than 1 enrollee
        """
        course = await self.session.get(Course, course_id)

        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course not found",
            )

        # Only the course creator can unpublish it
        if course.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to unpublish this course",
            )

        # Check if the course can be unpublished
        if course.total_enrollees > 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This course cannot be unpublished because other users have enrolled in it.",
            )

        # Update is_public to False
        course.is_public = False
        if course.category_id:
            await self._adjust_category_popularity(course.category_id, -1.0 - (course.total_enrollees * 0.1))

        # Update timestamp
        course.updated_at = datetime.now(timezone.utc)

        self.session.add(course)
        await self.session.flush()
        await self.session.refresh(course)
        updated_course = course
        return CourseResponse.model_validate(updated_course)

    async def delete_course(self, user_id: int, course_id: int) -> None:
        """
        Delete a course.

        Args:
            user_id: ID of the user attempting to delete
            course_id: ID of the course to delete

        Raises:
            HTTPException: If course not found, user is not the creator, or course is public
        """
        course = await self.session.get(Course, course_id)

        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course not found",
            )

        # Only the course creator can delete it
        if course.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to delete this course",
            )

        # Public courses cannot be deleted
        if course.is_public:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Public courses cannot be deleted",
            )

        # Delete course image from storage if it exists
        if course.image_url:
            deleted = self.storage_service.delete_file(course.image_url)
            if not deleted:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to delete course assets from storage. Course deletion aborted to prevent orphaned files.",
                )

        await self.session.delete(course)
        await self.session.flush()

    async def update_user_course_lessons_count(
        self, user_id: int, course_id: int
    ) -> Optional[UserCourse]:
        """
        Calculate and update user_course.total_lessons and user_course.completed_lessons.

        Fetches the user lessons (UserLesson) for that course and checks the ones where
        status is completed, and the total, then updates the user_course with the calculated values.

        Args:
            user_id: ID of the user
            course_id: ID of the course

        Returns:
            Updated UserCourse object

        Raises:
            HTTPException: If user course enrollment not found
        """
        user_course = await self._get_user_course(
            user_id=user_id, course_id=course_id
        )
        if not user_course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User course enrollment not found",
            )

        user_lessons = list(
            (
                await self.session.execute(
                    select(UserLesson).where(
                        col(UserLesson.user_id) == user_id,
                        col(UserLesson.course_id) == course_id,
                    )
                )
            )
            .scalars()
            .all()
        )

        # Fetch total lessons for the course from lessons table
        lessons = list(
            (
                await self.session.execute(
                    select(Lesson).where(col(Lesson.course_id) == course_id).limit(9999)
                )
            )
            .scalars()
            .all()
        )
        total_lessons = len(lessons)

        completed_lessons = sum(
            1 for ul in user_lessons if ul.status == ProgressStatus.COMPLETED
        )

        # Update user course record
        user_course.total_lessons = total_lessons
        user_course.completed_lessons = completed_lessons
        user_course.updated_at = datetime.now(timezone.utc)

        self.session.add(user_course)
        await self.session.flush()
        await self.session.refresh(user_course)
        return user_course


class CategoryService(Commitable):
    """Service for category business logic."""

    def __init__(self, session: AsyncSession, storage_service: StorageService):
        self.session = session
        self.storage_service = storage_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def create_category(self, category_data: dict) -> Category:
        """Create a new category."""
        existing_category = (
            await self.session.execute(
                select(Category).where(Category.name == category_data["name"])
            )
        ).scalar_one_or_none()
        if existing_category:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Category with this name already exists",
            )

        category = Category(**category_data)
        self.session.add(category)
        await self.session.flush()
        await self.session.refresh(category)
        return category

    async def get_category_by_id(self, category_id: int) -> Category:
        """Get a category by ID."""
        category = await self.session.get(Category, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )
        return category

    async def get_categories(
        self, page: int = 1, per_page: int = 100, search: Optional[str] = None, sort_by_popularity: bool = True
    ) -> List[Category]:
        """Get all categories."""
        skip = (page - 1) * per_page
        query = select(Category)
        if search:
            query = query.where(col(Category.name).contains(search))
        if sort_by_popularity:
            query = query.order_by(col(Category.popularity_score).desc(), col(Category.name))
        else:
            query = query.order_by(col(Category.name))
        return list((await self.session.execute(query.offset(skip).limit(per_page))).scalars().all())

    async def update_category(
        self, category_id: int, category_update: dict
    ) -> Category:
        """Update a category."""
        category = await self.session.get(Category, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        for field, value in category_update.items():
            if value is not None:
                setattr(category, field, value)

        self.session.add(category)
        await self.session.flush()
        await self.session.refresh(category)
        return category

    async def delete_category(self, category_id: int) -> None:
        """Delete a category."""
        category = await self.session.get(Category, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        if category.image_url:
            self.storage_service.delete_file(category.image_url)

        await self.session.delete(category)
        await self.session.flush()


class SubCategoryService(Commitable):
    """Service for sub-category business logic."""

    def __init__(
        self,
        session: AsyncSession,
        storage_service: StorageService,
    ):
        self.session = session
        self.storage_service = storage_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def create_subcategory(self, sub_category_data: dict) -> SubCategory:
        """Create a new sub-category."""
        category = await self.session.get(Category, sub_category_data["category_id"])
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        existing_subcategory = (
            await self.session.execute(
                select(SubCategory).where(SubCategory.name == sub_category_data["name"])
            )
        ).scalar_one_or_none()
        if existing_subcategory:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sub-category with this name already exists",
            )

        sub_category = SubCategory(**sub_category_data)
        self.session.add(sub_category)
        await self.session.flush()
        await self.session.refresh(sub_category)
        return sub_category

    async def get_subcategory_by_id(self, sub_category_id: int) -> SubCategory:
        """Get a sub-category by ID."""
        sub_category = await self.session.get(SubCategory, sub_category_id)
        if not sub_category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sub-category not found",
            )
        return sub_category

    async def get_subcategories(
        self,
        page: int = 1,
        per_page: int = 100,
        category_id: Optional[int] = None,
        search: Optional[str] = None,
        sort_by_popularity: bool = False,
    ) -> List[SubCategory]:
        """Get all sub-categories, optionally filtered by category, search query, and sorted by popularity."""
        skip = (page - 1) * per_page
        query = select(SubCategory)
        if category_id is not None:
            query = query.where(SubCategory.category_id == category_id)
        if search:
            query = query.where(col(SubCategory.name).contains(search))
        if sort_by_popularity:
            query = query.order_by(col(SubCategory.popularity_score).desc(), col(SubCategory.name))
        else:
            query = query.order_by(col(SubCategory.name))
        return list((await self.session.execute(query.offset(skip).limit(per_page))).scalars().all())

    async def update_subcategory(
        self, sub_category_id: int, sub_category_update: dict
    ) -> SubCategory:
        """Update a sub-category."""
        sub_category = await self.session.get(SubCategory, sub_category_id)
        if not sub_category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sub-category not found",
            )

        if (
            "category_id" in sub_category_update
            and sub_category_update["category_id"] is not None
        ):
            category = await self.session.get(
                Category, sub_category_update["category_id"]
            )
            if not category:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Category not found",
                )

        for field, value in sub_category_update.items():
            if value is not None:
                setattr(sub_category, field, value)

        self.session.add(sub_category)
        await self.session.flush()
        await self.session.refresh(sub_category)
        return sub_category

    async def delete_subcategory(self, sub_category_id: int) -> None:
        """Delete a sub-category."""
        sub_category = await self.session.get(SubCategory, sub_category_id)
        if not sub_category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sub-category not found",
            )

        if sub_category.image_url:
            self.storage_service.delete_file(sub_category.image_url)

        await self.session.delete(sub_category)
        await self.session.flush()
