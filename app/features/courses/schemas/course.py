"""Course request/response schemas."""

from pydantic import BaseModel, ConfigDict, Field
from typing import Any, Dict, List, Optional, TYPE_CHECKING
from datetime import datetime
from app.core.models import LearningPace, CourseLevel, ProgressStatus

if TYPE_CHECKING:
    from app.features.courses.schemas.review import ReviewSummary


class LessonOverview(BaseModel):
    """Overview of a lesson within a module."""

    title: str = Field(description="Lesson title")
    objectives: List[str] = Field(description="Learning objectives for this lesson")
    duration: str = Field(
        description="Estimated duration (e.g., '30 minutes', '1 hour')"
    )
    credit_cost: int = Field(default=0, description="The credit cost to generate this lesson's content")
    audio_credit_cost: int = Field(default=0, description="The credit cost to generate this lesson's audio")
    quiz_credit_cost: int = Field(default=0, description="The credit cost to generate this lesson's quiz")


class ModuleOverview(BaseModel):
    """Overview of a module within a course."""

    title: str = Field(description="Module title")
    description: str = Field(description="Module description")
    duration: str = Field(description="Estimated duration for the module")
    objectives: Optional[List[str]] = Field(
        default=None, description="Learning objectives for this module"
    )
    lessons: List[LessonOverview] = Field(description="List of lessons in this module", default=[])


class CourseOutline(BaseModel):
    """Complete course outline with modules and lessons."""

    title: str = Field(description="Course title")
    description: str = Field(description="Course description")
    duration: str = Field(description="Total estimated duration")
    level: CourseLevel = Field(
        default=CourseLevel.BEGINNER, description="The difficulty level of the course"
    )
    outline: List[ModuleOverview] = Field(description="List of modules in the course")


class CourseGenerationRequest(BaseModel):
    """Request schema for generating courses."""

    topic: str = Field(description="The topic or subject to learn")
    level: CourseLevel = Field(
        description="Difficulty level (e.g., 'beginner', 'intermediate', 'expert')",
        default=CourseLevel.INTERMEDIATE,
    )
    learning_pace: str = Field(
        description="Learning Pace eg(fast, balanced, thorough)", default="balanced"
    )
    duration_preference: Optional[str] = Field(
        default="4 weeks",
        description="Preferred course duration (e.g., '2 weeks', '30 hours')",
    )
    learning_goals: Optional[List[str]] = Field(
        default=None, description="Specific learning goals or topics to cover"
    )


class CourseDraftResponse(BaseModel):
    """Response schema for a saved course draft."""

    id: int
    user_id: int
    title: Optional[str] = None
    draft_json: Dict[str, Any]
    created_at: datetime
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class CourseDraftUpdate(BaseModel):
    """Schema for updating a saved course draft."""

    title: Optional[str] = None
    draft_json: Optional[CourseOutline] = None


class CreateCourseFromDraftRequest(BaseModel):
    """Request schema for creating a course from a saved draft."""

    draft_id: int = Field(description="ID of the saved course draft")


class CourseGenerationResponse(BaseModel):
    """Response schema for generated courses."""

    courses: Optional[List[CourseOutline]] = Field(
        default=None, description="List of generated course outlines"
    )
    drafts: Optional[List[CourseDraftResponse]] = Field(
        default=None, description="Saved course drafts"
    )

    class Config:
        from_attributes = True


class CategoryBase(BaseModel):
    """Base category schema."""

    name: Optional[str] = None
    description: Optional[str] = None
    image_url: Optional[str] = None
    popularity_score: Optional[float] = 0.0


class CategoryCreate(CategoryBase):
    """Schema for creating a category."""

    pass


class CategoryUpdate(BaseModel):
    """Schema for updating a category."""

    name: Optional[str] = None
    description: Optional[str] = None
    image_url: Optional[str] = None
    popularity_score: Optional[float] = None


class CategoryResponse(CategoryBase):
    """Schema for category response."""

    id: Optional[int] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class SubCategoryBase(BaseModel):
    """Base sub-category schema."""

    name: Optional[str] = None
    description: Optional[str] = None
    category_id: Optional[int] = None
    image_url: Optional[str] = None
    popularity_score: Optional[float] = 0.0


class SubCategoryCreate(SubCategoryBase):
    """Schema for creating a sub-category."""

    pass


class SubCategoryUpdate(BaseModel):
    """Schema for updating a sub-category."""

    name: Optional[str] = None
    description: Optional[str] = None
    category_id: Optional[int] = None
    image_url: Optional[str] = None
    popularity_score: Optional[float] = None


class SubCategoryResponse(SubCategoryBase):
    """Schema for sub-category response."""

    id: Optional[int] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# Database schemas
class CourseBase(BaseModel):
    """Base course schema with common fields."""

    title: Optional[str] = None
    description: Optional[str] = None
    duration: Optional[str] = None
    image_url: Optional[str] = None
    is_public: Optional[bool] = False
    category_id: Optional[int] = None
    sub_category_id: Optional[int] = None
    popularity_score: Optional[float] = 0.0


class CourseCreate(CourseBase):
    """Schema for creating a new course."""

    user_id: int


class CourseUpdate(BaseModel):
    """Schema for updating a course."""

    title: Optional[str] = None
    description: Optional[str] = None
    image_url: Optional[str] = None
    duration: Optional[str] = None
    is_public: Optional[bool] = None
    category_id: Optional[int] = None
    sub_category_id: Optional[int] = None
    popularity_score: Optional[float] = None
    total_enrollees: Optional[int] = None


class CoursePublishRequest(BaseModel):
    """Schema for publishing a course."""

    category_id: int
    sub_category_id: Optional[int] = None


class CourseResponse(CourseBase):
    """Schema for course responses."""

    id: Optional[int] = None
    user_id: Optional[int] = None
    level: Optional[CourseLevel] = CourseLevel.BEGINNER
    learning_pace: Optional[LearningPace] = LearningPace.BALANCED
    total_enrollees: Optional[int] = 0

    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    category: Optional["CategoryResponse"] = None
    sub_category: Optional["SubCategoryResponse"] = None
    review_summary: Optional["ReviewSummary"] = None

    class Config:
        from_attributes = True


class LessonResponse(BaseModel):
    """Schema for lesson response."""

    id: Optional[int] = None
    title: Optional[str] = None
    description: Optional[str] = None
    objectives: Optional[str] = None  # JSON string of objectives list
    order: Optional[int] = None
    credit_cost: int = 0
    audio_credit_cost: int = 0
    quiz_credit_cost: int = 0

    class Config:
        from_attributes = True


class ModuleResponse(BaseModel):
    """Schema for module response."""

    id: Optional[int] = None
    title: Optional[str] = None
    description: Optional[str] = None
    objectives: Optional[str] = None  # JSON string of objectives list
    order: Optional[int] = None
    lessons: Optional[List[LessonResponse]] = Field(default_factory=list)

    class Config:
        from_attributes = True


class CourseDetailResponse(CourseResponse):
    """Schema for course detail response including modules."""

    modules: Optional[List[ModuleResponse]] = Field(default_factory=list)


class UserCourseResponse(BaseModel):
    """Schema for user course response."""

    id: Optional[int] = None
    course_id: Optional[int] = None
    user_id: Optional[int] = None
    status: Optional[ProgressStatus] = None
    completed_modules: Optional[int] = None
    total_modules: Optional[int] = None
    current_module_id: Optional[int] = None
    current_lesson_id: Optional[int] = None
    completed_lessons: Optional[int] = None
    total_lessons: Optional[int] = None
    course: Optional[CourseResponse] = None

    class Config:
        from_attributes = True


class PaginatedCoursesResponse(BaseModel):
    """Schema for paginated courses response."""

    courses: Optional[List[CourseResponse]] = None
    page: Optional[int] = None
    per_page: Optional[int] = None
    total: Optional[int] = None

    class Config:
        from_attributes = True


class PaginatedUserCoursesResponse(BaseModel):
    """Schema for paginated user courses response."""

    courses: Optional[List[UserCourseResponse]] = None
    page: Optional[int] = None
    per_page: Optional[int] = None
    total: Optional[int] = None

    class Config:
        from_attributes = True


from app.features.courses.schemas.review import ReviewSummary  # noqa: E402

CourseResponse.model_rebuild()
