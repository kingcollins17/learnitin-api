"""Review service for business logic."""

from datetime import datetime, timezone
from typing import Optional
from async_lru import alru_cache
from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.common.service import Commitable
from app.core.models.course import Course
from app.core.models.review import Review
from app.features.courses.schemas.review import ReviewCreate, ReviewUpdate, ReviewResponse


async def get_course_review_summary(session: AsyncSession, course_id: int) -> dict:
    """Get average rating and total review count for a course."""
    statement = text(
        "SELECT SUM(rating) as total_sum, COUNT(*) as review_count "
        "FROM reviews "
        "WHERE course_id = :course_id"
    )
    result = await session.execute(statement, {"course_id": course_id})
    row = result.fetchone()

    if row and row[1] > 0:
        total_sum = float(row[0]) if row[0] is not None else 0.0
        total_reviews = int(row[1])
        return {
            "average_rating": round(total_sum / total_reviews, 2),
            "total_reviews": total_reviews,
        }
    return {"average_rating": 0.0, "total_reviews": 0}


@alru_cache(maxsize=1024)
async def get_cached_summary(
    course_id: int, session: AsyncSession
) -> Optional[dict]:
    """Cached wrapper to retrieve review summary for a course."""
    return await get_course_review_summary(session, course_id)


class ReviewService(Commitable):
    """Service for review write operations and popularity updates."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def _adjust_course_popularity(self, course_id: int, adjustment: float) -> None:
        course = await self.session.get(Course, course_id)
        if course:
            course.popularity_score = max(
                0.0, (getattr(course, "popularity_score", 0.0) or 0.0) + adjustment
            )
            self.session.add(course)
            await self.session.flush()

    async def _get_review_db(self, review_id: int) -> Review:
        review = await self.session.get(Review, review_id)
        if not review:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Review not found"
            )
        return review

    async def create_review(
        self, user_id: int, review_in: ReviewCreate
    ) -> ReviewResponse:
        """Create a new review for a course."""
        if not review_in.course_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="course_id is required",
            )
        course = await self.session.get(Course, review_in.course_id)
        if not course:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Course with ID {review_in.course_id} not found",
            )

        existing = (
            await self.session.execute(
                select(Review).where(
                    Review.user_id == user_id, Review.course_id == review_in.course_id
                )
            )
        ).scalar_one_or_none()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You have already reviewed this course",
            )

        review = Review(
            user_id=user_id,
            course_id=review_in.course_id,
            rating=review_in.rating,
            comment=review_in.comment,
        )
        self.session.add(review)
        await self.session.flush()
        await self.session.refresh(review)

        if review.rating in [4, 5]:
            await self._adjust_course_popularity(review.course_id, 1.0)
        elif review.rating in [1, 2]:
            await self._adjust_course_popularity(review.course_id, -1.0)

        get_cached_summary.cache_invalidate(review_in.course_id, self.session)
        return ReviewResponse.model_validate(review)

    async def update_review(
        self, user_id: int, review_id: int, review_in: ReviewUpdate
    ) -> ReviewResponse:
        """Update an existing review."""
        review = await self._get_review_db(review_id)

        if review.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to update this review",
            )

        old_rating = review.rating
        if review_in.rating is not None:
            review.rating = review_in.rating
        if review_in.comment is not None:
            review.comment = review_in.comment

        review.updated_at = datetime.now(timezone.utc)
        self.session.add(review)
        await self.session.flush()
        await self.session.refresh(review)

        new_rating = review.rating
        if old_rating != new_rating:
            old_contrib = 1.0 if old_rating in [4, 5] else (-1.0 if old_rating in [1, 2] else 0.0)
            new_contrib = 1.0 if new_rating in [4, 5] else (-1.0 if new_rating in [1, 2] else 0.0)
            adjustment = new_contrib - old_contrib
            if adjustment != 0.0:
                await self._adjust_course_popularity(review.course_id, adjustment)

        get_cached_summary.cache_invalidate(review.course_id, self.session)
        return ReviewResponse.model_validate(review)

    async def delete_review(self, user_id: int, review_id: int) -> None:
        """Delete a review by its ID."""
        review = await self._get_review_db(review_id)

        if review.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to delete this review",
            )

        await self.session.delete(review)
        await self.session.flush()

        rating_contrib = 1.0 if review.rating in [4, 5] else (-1.0 if review.rating in [1, 2] else 0.0)
        if rating_contrib != 0.0:
            await self._adjust_course_popularity(review.course_id, -rating_contrib)

        get_cached_summary.cache_invalidate(review.course_id, self.session)
