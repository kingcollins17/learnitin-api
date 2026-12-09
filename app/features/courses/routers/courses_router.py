"""Course API endpoints."""

from app.common.deps import get_current_user
from app.common.events import LogEvent, LogLevel, event_bus
from typing import Literal
from fastapi import APIRouter, Depends, status, HTTPException, Query, BackgroundTasks, File, UploadFile
from typing import List, Optional
import traceback
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, desc, select
from app.common.database.session import get_async_session
from app.common.deps import get_current_active_user, get_current_active_user_optional, HasSufficientCredits, get_active_admin
from app.common.config import settings
from app.common.responses import ApiResponse, success_response
from app.core.models.user import User
from app.services.storage_service import StorageService
from app.common.dependencies import (
    get_course_service,
    get_category_service,
    get_subcategory_service,
    get_course_generation_service,
    get_db_maintenance_service,
    DBMaintenanceService,
    run_db_maintenance_in_bg,
    get_credit_service,
    get_storage_service,
    get_background_job_service,
    get_course_draft_service,
)
from app.features.courses.services.course_draft_service import CourseDraftService
from app.core.models.background_job import BackgroundJobStatus, BackgroundJobType
from app.core.background_jobs.schemas import BackgroundJobCreate, BackgroundJobResponse
from app.core.background_jobs.background_job_service import BackgroundJobService
from app.features.courses.schemas.course import (
    CourseGenerationRequest,
    CourseGenerationResponse,
    CourseOutline,
    CourseResponse,
    CourseUpdate,
    CourseDetailResponse,
    UserCourseResponse,
    PaginatedCoursesResponse,
    PaginatedUserCoursesResponse,
    CategoryCreate,
    CategoryResponse,
    CategoryUpdate,
    SubCategoryCreate,
    SubCategoryResponse,
    SubCategoryUpdate,
    CoursePublishRequest,
    CourseDraftResponse,
    CourseDraftUpdate,
    CreateCourseFromDraftRequest,
)
from app.core.models import CourseDraft, UserCourse, CourseLevel, ProgressStatus
from app.features.courses.services.course_service import (
    CourseService,
    CategoryService,
    SubCategoryService,
)
from app.features.courses.services.course_generation_service import CourseGenerationService
from app.features.courses.tasks.course_tasks import (
    generate_course_background,
    generate_course_image_background,
)
from app.features.credits.credit_service import CreditService
from app.core.models.credit import CreditTransactionType

router = APIRouter()


@router.post(
    "/generate",
    response_model=ApiResponse[BackgroundJobResponse],
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_courses(
    request: CourseGenerationRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_active_user),
    job_service: BackgroundJobService = Depends(get_background_job_service),
    _credits: User = Depends(HasSufficientCredits(credit_requirement=settings.COURSE_GENERATION_COST)),
):
    """
    Trigger AI course generation in the background and return a job ID immediately.

    Poll `GET /api/v1/background-jobs/{job_id}` to check status and retrieve
    the saved draft ID (`resource_id` / `metadata_json["draft_id"]`) once completed.

    **Authentication required.**
    """
    try:
        assert current_user.id

        _, job = await job_service.add(
            BackgroundJobCreate(
                job_type=BackgroundJobType.CONTENT,
                status=BackgroundJobStatus.PENDING,
                user_id=current_user.id,
                resource_type="course_draft",
                metadata_json={"topic": request.topic},
            ),
            deduplicate=False,
        )
        await job_service.commit_all()
        assert job.id is not None

        background_tasks.add_task(
            generate_course_background,
            user_id=current_user.id,
            request_data=request.model_dump(mode="json"),
            background_job_id=job.id,
        )

        return success_response(
            data=BackgroundJobResponse.model_validate(job),
            details="Course generation started in background",
            status_code=status.HTTP_202_ACCEPTED,
        )
    except HTTPException:
        traceback.print_exc()
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate courses: {str(e)}",
        )


@router.post("/create", response_model=ApiResponse[CourseResponse])
async def create_course(
    request: CreateCourseFromDraftRequest,
    category_id: Optional[int] = Query(None, description="Category ID to assign to the course"),
    sub_category_id: Optional[int] = Query(None, description="Sub-category ID to assign to the course"),
    enroll: bool = Query(True, description="Whether to enroll the creator in the course"),
    is_public: bool = Query(False, description="Whether the course should be public"),
    service: CourseService = Depends(get_course_service),
    draft_service: CourseDraftService = Depends(get_course_draft_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Create a new course from a saved course draft.

    Looks up the draft by `draft_id`, copies its outline into a Course, Modules,
    and Lessons, and removes the consumed draft.
    """
    try:
        assert current_user.id  # Ensure user has an ID
        draft = await draft_service.get_by_id(request.draft_id)
        if not draft:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course draft not found",
            )
        if draft.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to use this course draft",
            )

        course_data = CourseOutline.model_validate(draft.draft_json)
        course = await service.create_course(
            user_id=current_user.id,
            course_data=course_data,
            category_id=category_id,
            sub_category_id=sub_category_id,
            is_public=is_public,
        )

        # Enroll the creator in the course (optional: could pass usage here too if tracking)
        if enroll:
            assert course.id
            await service.enroll_course(current_user.id, course.id)

        await draft_service.delete(draft)
        await draft_service.commit_all()

        return success_response(data=course, details="Course created successfully")
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create course: {str(e)}",
        )


# Course Draft Endpoints


@router.get("/drafts", response_model=ApiResponse[List[CourseDraftResponse]])
async def get_my_drafts(
    draft_ids: Optional[List[int]] = Query(None, description="Optional list of draft IDs to fetch"),
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(50, ge=1, le=100, description="Items per page"),
    session: AsyncSession = Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
):
    """List the authenticated user's saved course drafts, optionally filtered by `draft_ids`."""
    try:
        assert current_user.id
        skip = (page - 1) * per_page
        query = select(CourseDraft).where(col(CourseDraft.user_id) == current_user.id)
        if draft_ids is not None:
            if not draft_ids:
                return success_response(data=[], details="Retrieved 0 draft(s)")
            query = query.where(col(CourseDraft.id).in_(draft_ids))
        query = query.order_by(desc(col(CourseDraft.id))).offset(skip).limit(per_page)
        drafts = list((await session.execute(query)).scalars().all())
        return success_response(
            data=[CourseDraftResponse.model_validate(d) for d in drafts],
            details=f"Retrieved {len(drafts)} draft(s)",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch course drafts: {str(e)}",
        )


@router.get("/drafts/{draft_id}", response_model=ApiResponse[CourseDraftResponse])
async def get_draft_detail(
    draft_id: int,
    draft_service: CourseDraftService = Depends(get_course_draft_service),
    current_user: User = Depends(get_current_active_user),
):
    """Get a specific course draft by ID."""
    try:
        draft = await draft_service.get_by_id(draft_id)
        if not draft:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course draft not found",
            )
        if draft.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to access this course draft",
            )
        return success_response(
            data=CourseDraftResponse.model_validate(draft),
            details="Course draft retrieved successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch course draft: {str(e)}",
        )


@router.patch("/drafts/{draft_id}", response_model=ApiResponse[CourseDraftResponse])
async def update_draft(
    draft_id: int,
    update_data: CourseDraftUpdate,
    draft_service: CourseDraftService = Depends(get_course_draft_service),
    current_user: User = Depends(get_current_active_user),
):
    """Update a saved course draft."""
    try:
        draft = await draft_service.get_by_id(draft_id)
        if not draft:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course draft not found",
            )
        if draft.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to update this course draft",
            )
        updated = await draft_service.update(draft, update_data)
        await draft_service.commit_all()
        return success_response(
            data=CourseDraftResponse.model_validate(updated),
            details="Course draft updated successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update course draft: {str(e)}",
        )


@router.delete("/drafts/{draft_id}", response_model=ApiResponse[dict])
async def delete_draft(
    draft_id: int,
    draft_service: CourseDraftService = Depends(get_course_draft_service),
    current_user: User = Depends(get_current_active_user),
):
    """Delete a saved course draft."""
    try:
        draft = await draft_service.get_by_id(draft_id)
        if not draft:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course draft not found",
            )
        if draft.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to delete this course draft",
            )
        await draft_service.delete(draft)
        await draft_service.commit_all()
        return success_response(
            data={"deleted": True, "draft_id": draft_id},
            details="Course draft deleted successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete course draft: {str(e)}",
        )


@router.get("/credit-cost", response_model=ApiResponse[dict])
async def get_course_credit_cost():
    """
    Get the credit cost required to generate a new course.
    response.data - ```{"credit_cost": 10}```
    **No authentication required.**
    """
    return success_response(
        data={"credit_cost": settings.COURSE_GENERATION_COST},
        details="Course credit cost retrieved successfully",
    )


@router.patch("/{course_id}", response_model=ApiResponse[CourseResponse])
async def update_course(
    course_id: int,
    course_update: CourseUpdate,
    service: CourseService = Depends(get_course_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Update a course.

    Only the course creator can update their course.
    You can update the following fields:
    - title
    - description
    - duration
    - is_public

    **Authentication required** - only course creator can update.
    """
    try:
        assert current_user.id  # Ensure user has an ID

        # Convert Pydantic model to dict, excluding unset fields
        update_data = course_update.model_dump(exclude_unset=True)

        updated_course = await service.update_course(
            user_id=current_user.id,
            course_id=course_id,
            course_update=update_data,
            is_admin=current_user.is_superuser,
        )
        await service.commit_all()

        return success_response(
            data=updated_course,
            details="Course updated successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update course: {str(e)}",
        )


@router.delete("/{course_id}", response_model=ApiResponse[dict])
async def delete_course(
    course_id: int,
    bg: BackgroundTasks,
    service: CourseService = Depends(get_course_service),
    maintenance_service: DBMaintenanceService = Depends(get_db_maintenance_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Delete a course.

    Only the course creator can delete their course.
    This will also delete all associated modules and lessons.

    **Authentication required** - only course creator can delete.
    """
    try:
        assert current_user.id  # Ensure user has an ID

        await service.delete_course(
            user_id=current_user.id,
            course_id=course_id,
        )

        # Run DB maintenance in background
        bg.add_task(maintenance_service.run_all_maintenance)

        return success_response(
            data={"course_id": course_id},
            details="Course deleted successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete course: {str(e)}",
        )


@router.post("/{course_id}/publish", response_model=ApiResponse[CourseResponse])
async def publish_course(
    course_id: int,
    publish_data: CoursePublishRequest,
    background_tasks: BackgroundTasks,
    service: CourseService = Depends(get_course_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Publish a course to make it public.

    This endpoint updates the course to be public and assigns it to a category.
    If the course doesn't have an image, one will be generated in the background.

    **Authentication required** - only course creator can publish.
    """
    try:
        assert current_user.id  # Ensure user has an ID

        update_data = {
            "category_id": publish_data.category_id,
            "sub_category_id": publish_data.sub_category_id,
            "is_public": True,
        }

        updated_course = await service.update_course(
            user_id=current_user.id,
            course_id=course_id,
            course_update=update_data,
        )
        await service.commit_all()

        # Generate image in background if it's missing
        background_job_id: Optional[int] = None
        if not updated_course.image_url and settings.STORAGE_AVAILABLE:
            created, job = await background_job_service.add(
                BackgroundJobCreate(
                    job_type=BackgroundJobType.IMAGE,
                    status=BackgroundJobStatus.PENDING,
                    user_id=current_user.id,
                    resource_type="course",
                    resource_id=course_id,
                )
            )
            background_job_id = job.id
            if created:
                await background_job_service.commit_all()
                background_tasks.add_task(
                    generate_course_image_background,
                    course_id,
                    background_job_id=background_job_id,
                )

        return success_response(
            data=updated_course,
            details="Course published successfully",
            background_job_id=[background_job_id],
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to publish course: {str(e)}",
        )


@router.post("/{course_id}/unpublish", response_model=ApiResponse[CourseResponse])
async def unpublish_course(
    course_id: int,
    service: CourseService = Depends(get_course_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Unpublish a course to make it private.

    This endpoint updates the course to be private (is_public=False).
    Unpublishing is only allowed if the course has 1 or fewer enrollees.

    **Authentication required** - only course creator can unpublish.
    """
    try:
        assert current_user.id  # Ensure user has an ID

        updated_course = await service.unpublish_course(
            user_id=current_user.id,
            course_id=course_id,
        )
        await service.commit_all()

        return success_response(
            data=updated_course,
            details="Course unpublished successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to unpublish course: {str(e)}",
        )


@router.post("/{course_id}/enroll", response_model=ApiResponse[UserCourseResponse])
async def enroll_course(
    course_id: int,
    service: CourseService = Depends(get_course_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Enroll the current user in a course.

    Creates a UserCourse record if one doesn't exist.
    """
    try:
        assert current_user.id  # Ensure user has an ID
        user_course = await service.enroll_course(
            current_user.id, course_id
        )

        return success_response(
            data=user_course, details="Successfully enrolled in course"
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to enroll in course: {str(e)}",
        )


@router.post("/{course_id}/unenroll", response_model=ApiResponse[dict])
async def unenroll_course(
    course_id: int,
    service: CourseService = Depends(get_course_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Unenroll the current user from a course.

    Deletes the UserCourse record and all associated UserModules and UserLessons.
    """
    try:
        assert current_user.id  # Ensure user has an ID
        await service.unenroll_course(
            current_user.id, course_id
        )

        return success_response(
            data={"course_id": course_id}, details="Successfully unenrolled from course"
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to unenroll from course: {str(e)}",
        )


# User course endpoints (must come before /{course_id} to avoid path conflicts)
@router.get("/user/courses", response_model=ApiResponse[PaginatedUserCoursesResponse])
async def get_user_courses(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(10, ge=1, le=100, description="Items per page"),
    search: str | None = Query(None, description="Search for a course by title"),
    level: CourseLevel | None = Query(None, description="Filter by course level"),
    course_status: ProgressStatus | None = Query(
        None, alias="status", description="Filter by course status"
    ),
    service: CourseService = Depends(get_course_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Get all courses enrolled by the current user.

    Returns paginated list of user's enrolled courses with:
    - Course details
    - Enrollment status
    - Progress information

    **Note:** Most recently updated or enrolled courses appear first.

    **Authentication required.**
    """
    try:
        assert current_user.id  # Ensure user has an ID
        user_courses = await service.get_user_courses(
            user_id=current_user.id,
            page=page,
            per_page=per_page,
            search=search,
            level=level,
            status=course_status,
        )

        return success_response(
            data=PaginatedUserCoursesResponse(
                courses=user_courses,
                page=page,
                per_page=per_page,
                total=len(user_courses),
            ),
            details=f"Retrieved {len(user_courses)} enrolled course(s)",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch user courses: {str(e)}",
        )


@router.get("/user/courses/detail", response_model=ApiResponse[UserCourseResponse])
async def get_user_course_detail(
    course_id: int = Query(..., description="ID of the course"),
    service: CourseService = Depends(get_course_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Get detailed information about a specific user course enrollment.

    Returns:
    - Course details
    - Enrollment status
    - Progress information
    - Current lesson

    **Authentication required** - users can only access their own enrollments.
    """
    try:
        assert current_user.id  # Ensure user has an ID
        user_course = await service.get_user_course_detail(
            user_id=current_user.id,
            course_id=course_id,
        )
        if not user_course:
            raise HTTPException(status_code=404, detail='User course not found')

        if user_course.total_lessons in (0, None) or user_course.completed_lessons in (0, None):
            await service.update_user_course_lessons_count(
                user_id=current_user.id,
                course_id=course_id,
            )
            await service.commit_all()
            user_course = await service.get_user_course_detail(
                user_id=current_user.id,
                course_id=course_id,
            )

        return success_response(
            data=user_course,
            details="User course details retrieved successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch user course details: {str(e)}",
        )


# Category Endpoints


@router.post("/categories", response_model=ApiResponse[CategoryResponse])
async def create_category(
    category_data: CategoryCreate,
    service: CategoryService = Depends(get_category_service),
    admin: User = Depends(get_active_admin),
):
    """
    Create a new category.

    **Admin only.**
    """
    try:
        category = await service.create_category(category_data.model_dump())

        return success_response(
            data=category,
            details="Category created successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create category: {str(e)}",
        )


@router.get("/categories", response_model=ApiResponse[List[CategoryResponse]])
async def get_categories(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(100, ge=1, le=100, description="Items per page"),
    search: Optional[str] = Query(None, description="Search categories by name or description"),
    sort_by_popularity: bool = Query(False, description="Whether to sort categories by popularity score"),
    service: CategoryService = Depends(get_category_service),
):
    """
    Get all categories.

    **No authentication required.**
    """
    try:
        categories = await service.get_categories(
            page=page, per_page=per_page, search=search, sort_by_popularity=sort_by_popularity
        )

        return success_response(
            data=categories,
            details=f"Retrieved {len(categories)} categories",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch categories: {str(e)}",
        )


@router.get("/categories/{category_id}", response_model=ApiResponse[CategoryResponse])
async def get_category_by_id(
    category_id: int,
    service: CategoryService = Depends(get_category_service),
):
    """
    Get a category by ID.

    **No authentication required.**
    """
    try:
        category = await service.get_category_by_id(category_id)
        return success_response(
            data=category,
            details="Category retrieved successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch category: {str(e)}",
        )


@router.patch("/categories/{category_id}", response_model=ApiResponse[CategoryResponse])
async def update_category(
    category_id: int,
    category_update: CategoryUpdate,
    service: CategoryService = Depends(get_category_service),
    admin: User = Depends(get_active_admin),
):
    """
    Update a category.

    **Admin only.**
    """
    try:
        updated_category = await service.update_category(
            category_id,
            category_update.model_dump(exclude_unset=True),
        )

        return success_response(
            data=updated_category,
            details="Category updated successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update category: {str(e)}",
        )


@router.delete("/categories/{category_id}", response_model=ApiResponse[dict])
async def delete_category(
    category_id: int,
    service: CategoryService = Depends(get_category_service),
    admin: User = Depends(get_active_admin),
):
    """
    Delete a category.

    **Admin only.**
    """
    try:
        await service.delete_category(category_id)

        return success_response(
            data={"category_id": category_id},
            details="Category deleted successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete category: {str(e)}",
        )


# SubCategory Endpoints


@router.post("/sub-categories", response_model=ApiResponse[SubCategoryResponse])
async def create_subcategory(
    sub_category_data: SubCategoryCreate,
    service: SubCategoryService = Depends(get_subcategory_service),
    admin: User = Depends(get_active_admin),
):
    """
    Create a new sub-category.

    **Admin only.**
    """
    try:
        sub_category = await service.create_subcategory(sub_category_data.model_dump())

        return success_response(
            data=sub_category,
            details="Sub-category created successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create sub-category: {str(e)}",
        )


@router.get("/sub-categories", response_model=ApiResponse[List[SubCategoryResponse]])
async def get_subcategories(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(100, ge=1, le=100, description="Items per page"),
    category_id: int | None = Query(None, description="Filter by category ID"),
    search: Optional[str] = Query(None, description="Search sub-categories by name or description"),
    sort_by_popularity: bool = Query(False, description="Whether to sort sub-categories by popularity score"),
    service: SubCategoryService = Depends(get_subcategory_service),
):
    """
    Get all sub-categories, optionally filtered by category.

    **No authentication required.**
    """
    try:
        sub_categories = await service.get_subcategories(
            page=page,
            per_page=per_page,
            category_id=category_id,
            search=search,
            sort_by_popularity=sort_by_popularity,
        )

        return success_response(
            data=sub_categories,
            details=f"Retrieved {len(sub_categories)} sub-categories",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch sub-categories: {str(e)}",
        )


@router.get("/sub-categories/{sub_category_id}", response_model=ApiResponse[SubCategoryResponse])
async def get_subcategory_by_id(
    sub_category_id: int,
    service: SubCategoryService = Depends(get_subcategory_service),
):
    """
    Get a sub-category by ID.

    **No authentication required.**
    """
    try:
        sub_category = await service.get_subcategory_by_id(sub_category_id)
        return success_response(
            data=sub_category,
            details="Sub-category retrieved successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch sub-category: {str(e)}",
        )


@router.patch(
    "/sub-categories/{sub_category_id}", response_model=ApiResponse[SubCategoryResponse]
)
async def update_subcategory(
    sub_category_id: int,
    sub_category_update: SubCategoryUpdate,
    service: SubCategoryService = Depends(get_subcategory_service),
    admin: User = Depends(get_active_admin),
):
    """
    Update a sub-category.

    **Admin only.**
    """
    try:
        updated_sub_category = await service.update_subcategory(
            sub_category_id,
            sub_category_update.model_dump(exclude_unset=True),
        )

        return success_response(
            data=updated_sub_category,
            details="Sub-category updated successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update sub-category: {str(e)}",
        )


@router.delete("/sub-categories/{sub_category_id}", response_model=ApiResponse[dict])
async def delete_subcategory(
    sub_category_id: int,
    service: SubCategoryService = Depends(get_subcategory_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Delete a sub-category.

    **Authentication required.**
    """
    try:
        await service.delete_subcategory(sub_category_id)

        return success_response(
            data={"sub_category_id": sub_category_id},
            details="Sub-category deleted successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete sub-category: {str(e)}",
        )


@router.post("/categories-or-subcategories/upload-image", response_model=ApiResponse[dict])
async def upload_category_or_subcategory_image(
    type:Literal['category', 'subcategory']= Query(..., description="Specify 'category' or 'subcategory'"),
    id: int = Query(..., description="The ID of the category or subcategory to update"),
    file: UploadFile = File(..., description="The image file to upload"),
    current_user: User = Depends(get_active_admin),
    category_service: CategoryService = Depends(get_category_service),
    subcategory_service: SubCategoryService = Depends(get_subcategory_service),
    storage_service: StorageService = Depends(get_storage_service),
):
    """
    Upload an image for a category or subcategory.

    Uploads the image file to the `/Image/category` subfolder in the storage bucket.

    If type is 'category', only administrators can upload images.
    """
    try:
        # Check permissions for categories
        if type == "category" and not current_user.is_superuser:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators can upload category images",
            )

        # Read the file content
        file_bytes = await file.read()
        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File is empty",
            )

        # Generate destination path in bucket: sub folder Image/category
        import uuid
        file_ext = file.filename.split(".")[-1] if file.filename and "." in file.filename else "png"
        # Force a safe filename
        destination_path = f"Image/category/{type}_{id}_{uuid.uuid4()}.{file_ext}"

        # Upload using storage_service
        image_url = storage_service.upload_bytes(
            data=file_bytes,
            destination_path=destination_path,
            content_type=file.content_type or "image/png",
        )

        # Update category or subcategory in DB
        result_data = {}
        if type == "category":
            updated_item = await category_service.update_category(id, {"image_url": image_url})
            await category_service.commit_all()
            result_data = {
                "id": updated_item.id,
                "name": updated_item.name,
                "description": updated_item.description,
                "image_url": updated_item.image_url,
                "created_at": updated_item.created_at,
            }
        else:
            updated_item = await subcategory_service.update_subcategory(id, {"image_url": image_url})
            await subcategory_service.commit_all()
            result_data = {
                "id": updated_item.id,
                "category_id": updated_item.category_id,
                "name": updated_item.name,
                "description": updated_item.description,
                "image_url": updated_item.image_url,
                "created_at": updated_item.created_at,
            }

        return success_response(
            data=result_data,
            details=f"Successfully uploaded and assigned image for {type}",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        await event_bus.dispatch(
            LogEvent(
                level=LogLevel.ERROR,
                message=f"Failed to upload image: {str(e)}",
                data={"error": str(e), "traceback": traceback.format_exc()},
            )
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to upload image: {str(e)}",
        )


# General course endpoints
@router.get("", response_model=ApiResponse[PaginatedCoursesResponse])
async def get_courses(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(10, ge=1, le=100, description="Items per page"),
    is_public: bool | None = Query(None, description="Filter by public/private"),
    level: CourseLevel | None = Query(None, description="Filter by course level"),
    category_id: int | None = Query(None, description="Filter by category ID"),
    sub_category_id: int | None = Query(None, description="Filter by subcategory ID"),
    min_enrollees: int | None = Query(None, ge=0, description="Minimum enrollees"),
    search: str | None = Query(None, description="Search for a course by title"),
    sort_by_popularity: bool = Query(False, description="Whether to sort courses by popularity score"),
    service: CourseService = Depends(get_course_service),
    _maintenance: None = Depends(run_db_maintenance_in_bg),
):
    """
    Get all courses with pagination and optional filters.

    Courses are ordered by total enrollees (highest first) by default.

    **Query Parameters:**
    - `page`: Page number (default: 1)
    - `per_page`: Items per page (default: 10, max: 100)
    - `is_public`: Filter by public courses (optional)
    - `level`: Filter by course level (beginner, intermediate, expert) (optional)
    - `min_enrollees`: Filter by minimum number of enrollees (optional)
    - `sort_by_popularity`: Whether to sort by popularity score (optional)

    **No authentication required** - returns public courses by default.
    """
    try:
        courses = await service.get_courses(
            page=page,
            per_page=per_page,
            is_public=is_public,
            level=level,
            category_id=category_id,
            sub_category_id=sub_category_id,
            min_enrollees=min_enrollees,
            search=search,
            sort_by_popularity=sort_by_popularity,
        )

        return success_response(
            data=PaginatedCoursesResponse(
                courses=courses,
                page=page,
                per_page=per_page,
                total=len(courses),
            ),
            details=f"Retrieved {len(courses)} course(s)",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch courses: {str(e)}",
        )


@router.get("/{course_id}", response_model=ApiResponse[CourseDetailResponse])
async def get_course_detail(
    course_id: int,
    background_tasks: BackgroundTasks,
    service: CourseService = Depends(get_course_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
    current_user: User | None = Depends(get_current_active_user_optional),
    _maintenance: None = Depends(run_db_maintenance_in_bg),
):
    """
    Get course detail with all modules and lessons.

    Returns the complete course structure including:
    - Course metadata
    - All modules in order
    - All lessons within each module

    **No authentication required** for public courses.
    """
    try:
        course = await service.get_course_detail(course_id)

        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Course not found",
            )

        # Access check: if private, only creator can access
        if not course.is_public:
            if not current_user or current_user.id != course.user_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Course cannot be accessed",
                )

        # Generate image in background if it's missing
        background_job_id: Optional[int] = None
        if not course.image_url and settings.STORAGE_AVAILABLE:
            created, job = await background_job_service.add(
                BackgroundJobCreate(
                    job_type=BackgroundJobType.IMAGE,
                    status=BackgroundJobStatus.PENDING,
                    user_id=current_user.id if current_user else course.user_id,
                    resource_type="course",
                    resource_id=course_id,
                )
            )
            background_job_id = job.id
            if created:
                await background_job_service.commit_all()
                background_tasks.add_task(
                    generate_course_image_background,
                    course_id,
                    background_job_id=background_job_id,
                )

        return success_response(
            data=course,
            details="Course details retrieved successfully",
            background_job_id=[background_job_id],
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch course details: {str(e)}",
        )
