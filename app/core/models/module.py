"""Module database models."""

from datetime import datetime, timezone
from typing import Optional
from sqlmodel import Field, SQLModel
from app.core.models.course import ProgressStatus
from sqlmodel import Field, SQLModel, Relationship, Column
from sqlalchemy import Text, UniqueConstraint, ForeignKey, Integer
from typing import List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.models import Course
    from app.core.models.lesson import Lesson


class Module(SQLModel, table=True):
    """Module model for database."""

    __tablename__ = "modules"

    id: Optional[int] = Field(default=None, primary_key=True)
    course_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    title: str = Field(nullable=False)
    module_slug: str = Field(nullable=False, index=True)
    description: Optional[str] = Field(default=None, sa_column=Column(Text))
    objectives: Optional[str] = Field(
        default=None, sa_column=Column(Text)
    )  # JSON string of objectives list
    order: int = Field(default=0, nullable=False)  # Order within the course
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: Optional[datetime] = Field(default=None)

    course: "Course" = Relationship(back_populates="modules")
    lessons: List["Lesson"] = Relationship(
        back_populates="module",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "order_by": "Lesson.order, Lesson.id",
        },
    )

    class Config:
        """Pydantic config."""

        from_attributes = True


class UserModule(SQLModel, table=True):
    """User Module junction table."""

    __tablename__ = "user_modules"
    __table_args__ = (
        UniqueConstraint("user_id", "module_id", name="unique_user_module"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    course_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    module_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("modules.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    status: ProgressStatus = Field(default=ProgressStatus.IN_PROGRESS)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: Optional[datetime] = Field(default=None)

    class Config:
        """Pydantic config."""

        from_attributes = True
