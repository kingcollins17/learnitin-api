"""Service for managing course drafts."""

from datetime import datetime, timezone
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, desc, select

from app.common.service import Commitable
from app.core.models import CourseDraft
from app.features.courses.schemas.course import CourseDraftUpdate, CourseOutline


class CourseDraftService(Commitable):
    """Service for creating, reading, updating, and deleting course drafts."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def add(self, user_id: int, outline: CourseOutline) -> CourseDraft:
        """Save a generated CourseOutline as a draft for the user."""
        now_utc = datetime.now(timezone.utc)
        draft = CourseDraft(
            user_id=user_id,
            title=outline.title,
            draft_json=outline.model_dump(mode="json"),
            created_at=now_utc,
        )
        self.session.add(draft)
        await self.session.flush()
        await self.session.refresh(draft)
        return draft

    async def get_by_id(self, draft_id: int) -> Optional[CourseDraft]:
        """Fetch a course draft by ID."""
        query = select(CourseDraft).where(col(CourseDraft.id) == draft_id)
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def list_by_user(
        self,
        user_id: int,
        skip: int = 0,
        limit: int = 50,
    ) -> List[CourseDraft]:
        """List all course drafts owned by a user, newest first."""
        query = (
            select(CourseDraft)
            .where(col(CourseDraft.user_id) == user_id)
            .order_by(desc(col(CourseDraft.id)))
            .offset(skip)
            .limit(limit)
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def update(
        self,
        draft: CourseDraft,
        update_data: CourseDraftUpdate,
    ) -> CourseDraft:
        """Update an existing course draft's title or outline JSON."""
        if update_data.title is not None:
            draft.title = update_data.title
        if update_data.draft_json is not None:
            draft.draft_json = update_data.draft_json.model_dump(mode="json")
            if update_data.title is None:
                draft.title = update_data.draft_json.title

        draft.updated_at = datetime.now(timezone.utc)
        self.session.add(draft)
        await self.session.flush()
        await self.session.refresh(draft)
        return draft

    async def delete(self, draft: CourseDraft) -> None:
        """Delete a course draft."""
        await self.session.delete(draft)
        await self.session.flush()

