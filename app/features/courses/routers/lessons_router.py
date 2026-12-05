"""Lesson API endpoints."""

from app.common.deps import get_active_admin
from fastapi import (
    APIRouter,
    Depends,
    status,
    HTTPException,
    Query,
    Path,
    Body,
    BackgroundTasks,
)
from typing import List, Optional
import traceback
from app.common.database.session import get_async_session
from app.common.dependencies import (
    get_lesson_service,
    get_user_lesson_service,
    get_notification_service,
    get_credit_service,
    get_streak_service,
    get_background_job_service,
)
from app.core.models.background_job import BackgroundJobStatus, BackgroundJobType
from app.core.background_jobs.schemas import BackgroundJobCreate, BackgroundJobResponse
from app.core.background_jobs.background_job_service import ACTIVE_JOB_STATUSES, BackgroundJobService
from app.features.courses.services.streak_service import StreakService
from app.core.notifications.notification_service import NotificationService
from app.common.deps import get_current_active_user, HasSufficientLessonCredits
from app.common.responses import ApiResponse, success_response
from app.core.models.user import User
from app.features.courses.schemas.lesson import (
    LessonResponse,
    LessonDetailResponse,
    LessonCreate,
    LessonUpdate,
    PaginatedLessonsResponse,
    UserLessonResponse,
    UserLessonCreate,
    UserLessonUpdate,
    PaginatedUserLessonsResponse,
    LessonAudioResponse,
    StartLessonResponse,
    CompleteLessonResponse,
    TrackedLessonsResponse,
)
from app.features.courses.services.lesson_service import LessonService, UserLessonService
from app.features.credits.credit_service import CreditService


from app.features.courses.tasks.lesson_tasks import (
    generate_audio_background,
    generate_lesson_content_background,
)
from app.common.events.bus import event_bus
from app.common.events import CourseCompletedEvent

router = APIRouter()


# Lesson Endpoints


@router.get("", response_model=ApiResponse[PaginatedLessonsResponse])
async def get_lessons(
    module_id: int | None = Query(None, description="Filter by module ID"),
    course_id: int | None = Query(None, description="Filter by course ID"),
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(100, ge=1, le=100, description="Items per page"),
    service: LessonService = Depends(get_lesson_service),
):
    """
    Get lessons filtered by module or course.

    **Query Parameters:**
    - `module_id`: Filter by module ID (optional)
    - `course_id`: Filter by course ID (optional)
    - `page`: Page number (default: 1)
    - `per_page`: Items per page (default: 100, max: 100)

    **Note:** Provide either module_id or course_id.

    **No authentication required** for public courses.
    """
    try:

        if module_id:
            lessons = await service.get_lessons_by_module(
                module_id=module_id, page=page, per_page=per_page
            )
        elif course_id:
            lessons = await service.get_lessons_by_course(
                course_id=course_id, page=page, per_page=per_page
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please provide either module_id or course_id",
            )

        lessons_response = [LessonResponse.model_validate(l) for l in lessons]

        response_data = PaginatedLessonsResponse(
            lessons=lessons_response,
            page=page,
            per_page=per_page,
            total=len(lessons),
        )

        return success_response(
            data=response_data,
            details=f"Retrieved {len(lessons)} lesson(s)",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch lessons: {str(e)}",
        )


@router.get("/tracked", response_model=ApiResponse[TrackedLessonsResponse])
async def get_tracked_lessons(
    _admin: User = Depends(get_active_admin),
    service: LessonService = Depends(get_lesson_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
):
    """
    Get all lessons currently undergoing audio or content generation.

    **Authentication required.**
    """
    try:
        audio_jobs = await background_job_service.list(
            job_type=BackgroundJobType.AUDIO,
            resource_type="lesson",
            statuses=ACTIVE_JOB_STATUSES,
        )
        content_jobs = await background_job_service.list(
            job_type=BackgroundJobType.CONTENT,
            resource_type="lesson",
            statuses=ACTIVE_JOB_STATUSES,
        )
        audio_ids = list({j.resource_id for j in audio_jobs if j.resource_id is not None})
        content_ids = list({j.resource_id for j in content_jobs if j.resource_id is not None})

        audio_lessons = await service.get_lessons_by_ids(audio_ids)
        content_lessons = await service.get_lessons_by_ids(content_ids)

        response_data = TrackedLessonsResponse(
            audio_generation=[LessonResponse.model_validate(l) for l in audio_lessons],
            content_generation=[LessonResponse.model_validate(l) for l in content_lessons],
        )
        return success_response(
            data=response_data,
            details="Retrieved tracked lessons successfully",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch tracked lessons: {str(e)}",
        )


@router.get(
    "/{lesson_id}/generation-states",
    response_model=ApiResponse[List[BackgroundJobResponse]],
)
async def get_lesson_generation_states(
    lesson_id: int = Path(..., description="ID of the lesson"),
    generation_type: Optional[BackgroundJobType] = Query(
        None, description="Filter by generation type ('content', 'image', 'audio', or 'quiz')"
    ),
    statuses: Optional[List[str]] = Query(
        None, description="Filter by generation status ('pending', 'in_progress', 'completed', 'failed')"
    ),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Fetch background job states for a specific lesson.

    **Authentication required.**
    """
    try:
        jobs = await background_job_service.list(
            resource_type="lesson",
            resource_id=lesson_id,
            job_type=generation_type,
            statuses=statuses,
        )
        response_data = [BackgroundJobResponse.model_validate(job) for job in jobs]
        return success_response(
            data=response_data,
            details=f"Retrieved {len(response_data)} generation state(s)",
        )
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch generation states: {str(e)}",
        )


@router.get("/{lesson_id}", response_model=ApiResponse[LessonDetailResponse])
async def get_lesson(
    lesson_id: int,
    background_tasks: BackgroundTasks,
    service: LessonService = Depends(get_lesson_service),
    user_lesson_service: UserLessonService = Depends(get_user_lesson_service),
    notification_service: NotificationService = Depends(get_notification_service),
    current_user: User = Depends(get_current_active_user),
    credit_service: CreditService = Depends(get_credit_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
):
    """
    Get a specific lesson by ID.

    **Authentication required.**
    """
    try:
        assert current_user.id
        lesson = await service.get_lesson_by_id(lesson_id)

        if not lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lesson not found",
            )

        # Check if lesson is unlocked for the user
        user_lesson = await user_lesson_service.get_by_user_and_lesson(
            user_id=current_user.id, lesson_id=lesson_id
        )

        if not user_lesson or not user_lesson.is_lesson_unlocked:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This lesson is locked. You need to start the lesson first.",
            )

        message = "Lesson retrieved successfully"
        background_job_id: Optional[int] = None

        # Trigger background generation if content is missing
        if not lesson.content:
            started, job = await background_job_service.add(
                BackgroundJobCreate(
                    job_type=BackgroundJobType.CONTENT,
                    status=BackgroundJobStatus.PENDING,
                    user_id=current_user.id,
                    resource_type="lesson",
                    resource_id=lesson_id,
                )
            )
            background_job_id = job.id
            if started:
                await background_job_service.commit_all()
                background_tasks.add_task(
                    generate_lesson_content_background,
                    lesson_id=lesson_id,
                    lesson_service=service,
                    notification_service=notification_service,
                    credit_service=credit_service,
                    user_id=current_user.id,
                    course_id=lesson.course_id,
                    module_id=lesson.module_id,
                    background_job_id=background_job_id,
                )
                message = "Lesson content is being prepared. Please check back shortly."
            else:
                message = (
                    "Lesson content is already being prepared. Please wait a moment."
                )

        return success_response(
            data=lesson,
            details=message,
            background_job_id=background_job_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch lesson: {str(e)}",
        )


@router.patch("/{lesson_id}", response_model=ApiResponse[LessonDetailResponse])
async def update_lesson(
    lesson_id: int,
    lesson_update: LessonUpdate,
    service: LessonService = Depends(get_lesson_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Update a lesson.

    **Authentication required.**
    """
    try:
        updated_lesson = await service.update_lesson(
            lesson_id=lesson_id,
            lesson_update=lesson_update.model_dump(exclude_unset=True),
        )

        return success_response(
            data=updated_lesson,
            details="Lesson updated successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update lesson: {str(e)}",
        )


# UserLesson Endpoints


@router.post("/{lesson_id}/start", response_model=ApiResponse[StartLessonResponse])
async def start_lesson(
    lesson_id: int,
    background_tasks: BackgroundTasks,
    timezone: str = Query("UTC", description="User local timezone"),
    lesson_service: LessonService = Depends(get_lesson_service),
    user_lesson_service: UserLessonService = Depends(get_user_lesson_service),
    notification_service: NotificationService = Depends(get_notification_service),
    streak_service: StreakService = Depends(get_streak_service),
    session=Depends(get_async_session),
    current_user: User = Depends(get_current_active_user),
    _credits: User = Depends(HasSufficientLessonCredits("content")),
    credit_service: CreditService = Depends(get_credit_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
):
    """
    Start a lesson (create user lesson progress record).

    **Authentication required.**
    """
    try:
        assert current_user.id

        # 1. Fetch lesson details first to get context (module_id, course_id)
        lesson = await lesson_service.get_lesson_by_id(lesson_id)

        if not lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lesson not found",
            )

        # Check if user is enrolled in the course
        is_enrolled = await user_lesson_service.is_user_enrolled(
            user_id=current_user.id, course_id=lesson.course_id
        )

        if not is_enrolled:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You must be enrolled in the course to start a lesson",
            )

        # 2. Start the lesson (create record)
        user_lesson = await user_lesson_service.start_lesson(
            user_id=current_user.id,
            lesson_id=lesson_id,
            module_id=lesson.module_id,
            course_id=lesson.course_id,
           
        )
        await user_lesson_service.commit_all()

        # Log streak progress event
        await streak_service.log_progress_event(
            user_id=current_user.id,
            course_id=lesson.course_id,
            lesson_id=lesson_id,
            event_type="lesson_started",
            timezone_str=timezone,
        )
        await streak_service.commit_all()

        # 3. Check and handle content availability
        is_content_available = True
        message = "Lesson started successfully"
        background_job_id: Optional[int] = None

        if not lesson.content:
            is_content_available = False
            # Trigger background generation if not already in progress
            started, job = await background_job_service.add(
                BackgroundJobCreate(
                    job_type=BackgroundJobType.CONTENT,
                    status=BackgroundJobStatus.PENDING,
                    user_id=current_user.id,
                    resource_type="lesson",
                    resource_id=lesson_id,
                )
            )
            background_job_id = job.id
            if started:
                await background_job_service.commit_all()
                background_tasks.add_task(
                    generate_lesson_content_background,
                    lesson_id=lesson_id,
                    lesson_service=lesson_service,
                    notification_service=notification_service,
                    credit_service=credit_service,
                    user_id=current_user.id,
                    course_id=lesson.course_id,
                    module_id=lesson.module_id,
                    background_job_id=background_job_id,
                )
                message = "Lesson content is being prepared. You will be notified when it's ready."
            else:
                message = (
                    "Lesson content is already being prepared. Please wait a moment."
                )

        response_data = StartLessonResponse(
            user_lesson=UserLessonResponse.model_validate(user_lesson),
            is_content_available=is_content_available,
        )

        return success_response(
            data=response_data,
            details=message,
            background_job_id=background_job_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start lesson: {str(e)}",
        )


@router.get("/user/lessons", response_model=ApiResponse[PaginatedUserLessonsResponse])
async def get_user_lessons(
    module_id: int | None = Query(None, description="Filter by module ID"),
    course_id: int | None = Query(None, description="Filter by course ID"),
    service: UserLessonService = Depends(get_user_lesson_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Get all user lessons filtered by module or course.

    **Query Parameters:**
    - `module_id`: Filter by module ID (optional)
    - `course_id`: Filter by course ID (optional)

    **Note:** Provide either module_id or course_id.

    **Authentication required.**
    """
    try:
        assert current_user.id

        if module_id:
            user_lessons = await service.get_user_lessons_by_module(
                user_id=current_user.id,
                module_id=module_id,
            )
        elif course_id:
            user_lessons = await service.get_user_lessons_by_course(
                user_id=current_user.id,
                course_id=course_id,
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please provide either module_id or course_id",
            )

        user_lessons_response = [
            UserLessonResponse.model_validate(ul) for ul in user_lessons
        ]

        response_data = PaginatedUserLessonsResponse(
            user_lessons=user_lessons_response,
            page=1,
            per_page=len(user_lessons),
            total=len(user_lessons),
        )

        return success_response(
            data=response_data,
            details=f"Retrieved {len(user_lessons)} user lesson(s)",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch user lessons: {str(e)}",
        )


@router.get("/user/lessons/detail", response_model=ApiResponse[UserLessonResponse])
async def get_user_lesson(
    lesson_id: int = Query(..., description="ID of the lesson"),
    service: UserLessonService = Depends(get_user_lesson_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Get user lesson progress for a specific lesson.

    **Authentication required.**
    """
    try:
        assert current_user.id
        user_lesson = await service.get_user_lesson(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )

        return success_response(
            data=user_lesson,
            details="User lesson retrieved successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch user lesson: {str(e)}",
        )


@router.patch("/user/lessons/update", response_model=ApiResponse[UserLessonResponse])
async def update_user_lesson(
    lesson_id: int = Query(..., description="ID of the lesson"),
    user_lesson_update: Optional[UserLessonUpdate] = Body(None),
    service: UserLessonService = Depends(get_user_lesson_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Update user lesson progress.

    **Authentication required.**
    """
    try:
        assert current_user.id

        update_data = (
            user_lesson_update.model_dump(exclude_unset=True)
            if user_lesson_update
            else {}
        )

        user_lesson = await service.update_user_lesson(
            user_id=current_user.id,
            lesson_id=lesson_id,
            update_data=update_data,
        )

        return success_response(
            data=user_lesson,
            details="User lesson updated successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update user lesson: {str(e)}",
        )


@router.post("/user/lessons/unlock", response_model=ApiResponse[UserLessonResponse])
async def unlock_lesson(
    lesson_id: int = Query(..., description="ID of the lesson"),
    service: UserLessonService = Depends(get_user_lesson_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Unlock a lesson for the current user.

    **Authentication required.**
    """
    try:
        assert current_user.id
        user_lesson = await service.unlock_lesson(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )

        return success_response(
            data=user_lesson,
            details="Lesson unlocked successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to unlock lesson: {str(e)}",
        )


@router.post(
    "/user/lessons/unlock-audio", response_model=ApiResponse[UserLessonResponse]
)
async def unlock_audio(
    background_tasks: BackgroundTasks,
    lesson_id: int = Query(..., description="ID of the lesson"),
    provider: Optional[str] = Query(None, description="Audio TTS provider ('google' or 'deepgram')"),
    lesson_service: LessonService = Depends(get_lesson_service),
    user_lesson_service: UserLessonService = Depends(get_user_lesson_service),
    current_user: User = Depends(get_current_active_user),
    _credits: User = Depends(HasSufficientLessonCredits("audio")),
    credit_service: CreditService = Depends(get_credit_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
):
    """
    Unlock audio for a lesson.

    Generates audio if missing and marks as unlocked.
    """
    try:
        assert current_user.id is not None, 'User ID cannot be None'

        # 1. Get the lesson
        lesson = await lesson_service.get_lesson_by_id(lesson_id)
        if not lesson:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lesson not found",
            )

        existing_user_lesson = await user_lesson_service.get_by_user_and_lesson(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )
        was_locked = not existing_user_lesson or not existing_user_lesson.is_audio_unlocked

        # 2. Unlock audio for user (usage increment is now inside this service call)
        user_lesson = await user_lesson_service.unlock_audio(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )
        await user_lesson_service.commit_all()

        # 3. Check for existing audio parts
        existing_audios = await lesson_service.get_audios_by_lesson_id(lesson_id)
        message = "Audio unlocked successfully"
        background_job_id: Optional[int] = None

        if not existing_audios:
            if not lesson.content:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Lesson content is empty, cannot generate audio.",
                )

            # Trigger background generation if not already in progress
            started, job = await background_job_service.add(
                BackgroundJobCreate(
                    job_type=BackgroundJobType.AUDIO,
                    status=BackgroundJobStatus.PENDING,
                    user_id=current_user.id,
                    resource_type="lesson",
                    resource_id=lesson_id,
                    metadata_json={"provider": provider} if provider else None,
                )
            )
            background_job_id = job.id
            if started:
                await background_job_service.commit_all()
                background_tasks.add_task(
                    generate_audio_background,
                    lesson_id=lesson_id,
                    lesson_service=lesson_service,
                    credit_service=credit_service,
                    user_id=current_user.id,
                    provider=provider,
                    user_lesson_service=user_lesson_service,
                    refund_on_error=was_locked,
                    background_job_id=background_job_id,
                )
                message = "Audio is being prepared. Please check back shortly."
            else:
                message = "Audio is already being prepared. Please check back shortly."

        # Prepare response with audio parts
        response = UserLessonResponse.model_validate(user_lesson)
        # Include audio parts in response
        response.audios = [
            LessonAudioResponse.model_validate(audio) for audio in existing_audios
        ]

        return success_response(
            data=response,
            details=message,
            background_job_id=background_job_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to unlock audio: {str(e)}",
        )


@router.post(
    "/user/lessons/unlock-quiz", response_model=ApiResponse[UserLessonResponse]
)
async def unlock_quiz(
    lesson_id: int = Query(..., description="ID of the lesson"),
    user_lesson_service: UserLessonService = Depends(get_user_lesson_service),
    current_user: User = Depends(get_current_active_user),
    _credits: User = Depends(HasSufficientLessonCredits("quiz")),
):
    """
    Unlock quiz for a lesson.
    """
    try:
        assert current_user.id

        # Unlock quiz and deduct credits inside the service
        user_lesson = await user_lesson_service.unlock_quiz(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )
        await user_lesson_service.commit_all()

        return success_response(
            data=user_lesson,
            details="Quiz unlocked successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to unlock quiz: {str(e)}",
        )


@router.post(
    "/user/lessons/complete-quiz", response_model=ApiResponse[UserLessonResponse]
)
async def complete_quiz(
    lesson_id: int = Query(..., description="ID of the lesson"),
    timezone: str = Query("UTC", description="User local timezone"),
    service: UserLessonService = Depends(get_user_lesson_service),
    streak_service: StreakService = Depends(get_streak_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Mark quiz as completed for a lesson.

    **Authentication required.**
    """
    try:
        assert current_user.id
        user_lesson = await service.complete_quiz(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )

        # Log streak progress event
        await streak_service.log_progress_event(
            user_id=current_user.id,
            course_id=user_lesson.course_id,
            lesson_id=lesson_id,
            event_type="quiz_completed",
            timezone_str=timezone,
        )
        await streak_service.commit_all()

        return success_response(
            data=user_lesson,
            details="Quiz completed successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to complete quiz: {str(e)}",
        )


@router.post(
    "/user/lessons/complete", response_model=ApiResponse[CompleteLessonResponse]
)
async def complete_lesson(
    lesson_id: int = Query(..., description="ID of the lesson"),
    timezone: str = Query("UTC", description="User local timezone"),
    service: UserLessonService = Depends(get_user_lesson_service),
    streak_service: StreakService = Depends(get_streak_service),
    current_user: User = Depends(get_current_active_user),
):
    """
    Mark a lesson as completed.

    **Authentication required.**
    """
    try:
        assert current_user.id
        result = await service.complete_lesson(
            user_id=current_user.id,
            lesson_id=lesson_id,
        )

        response_data = CompleteLessonResponse(
            user_lesson=UserLessonResponse.model_validate(result.user_lesson),
            has_completed_module=result.has_completed_module,
            has_completed_course=result.has_completed_course,
        )

        # Log streak progress event
        await streak_service.log_progress_event(
            user_id=current_user.id,
            course_id=result.user_lesson.course_id,
            lesson_id=lesson_id,
            event_type="lesson_completed",
            timezone_str=timezone,
        )

        # Dispatch event if course completed
        if result.has_completed_course:
            await event_bus.dispatch(
                CourseCompletedEvent(
                    course_id=result.user_lesson.course_id,
                    user_id=current_user.id,
                )
            )

        await streak_service.commit_all()

        return success_response(
            data=response_data,
            details="Lesson completed successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to complete lesson: {str(e)}",
        )


@router.get(
    "/{lesson_id}/audios", response_model=ApiResponse[List[LessonAudioResponse]]
)
async def get_lesson_audios(
    lesson_id: int,
    background_tasks: BackgroundTasks,
    provider: Optional[str] = Query(None, description="Audio TTS provider ('google' or 'deepgram')"),
    service: LessonService = Depends(get_lesson_service),
    current_user: User = Depends(get_current_active_user),
    credit_service: CreditService = Depends(get_credit_service),
    background_job_service: BackgroundJobService = Depends(get_background_job_service),
):
    """
    Get all audio segments for a lesson.

    **Access Restricted:**
    - Must have started the lesson (UserLesson record exists).
    - Audio must be unlocked for the user.

    **Authentication required.**
    """
    try:
        assert current_user.id
        audios = await service.get_lesson_audios(
            user_id=current_user.id, lesson_id=lesson_id
        )

        message = f"Retrieved {len(audios)} audio segment(s)"
        background_job_id: Optional[int] = None

        if not audios:
            lesson = await service.get_lesson_by_id(lesson_id)
            if lesson and lesson.content:
                started, job = await background_job_service.add(
                    BackgroundJobCreate(
                        job_type=BackgroundJobType.AUDIO,
                        status=BackgroundJobStatus.PENDING,
                        user_id=current_user.id,
                        resource_type="lesson",
                        resource_id=lesson_id,
                        metadata_json={"provider": provider} if provider else None,
                    )
                )
                background_job_id = job.id
                if started:
                    await background_job_service.commit_all()
                    background_tasks.add_task(
                        generate_audio_background,
                        lesson_id=lesson_id,
                        lesson_service=service,
                        credit_service=credit_service,
                        user_id=current_user.id,
                        provider=provider,
                        background_job_id=background_job_id,
                    )
                    message = "Audio is being generated. Please check back shortly."
                else:
                    message = "Audio generation is already in progress. Please check back shortly."

        return success_response(
            data=audios,
            details=message,
            background_job_id=background_job_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch lesson audios: {str(e)}",
        )
