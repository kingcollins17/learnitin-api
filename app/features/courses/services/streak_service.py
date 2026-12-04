"""Service for managing streaks business logic."""

import logging
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.common.service import Commitable
from app.common.config import settings
from app.common.events import event_bus, NotificationInAppPushEvent, InAppEventType
from app.core.models import ProgressStatus, UserCourse
from app.core.models.credit import CreditTransactionType
from app.core.models.streak import CourseDailyStreak, CourseProgressEvent
from app.features.credits.credit_service import CreditService
from app.features.courses.schemas.streak import (
    CourseStreakResponse,
    DashboardStatsResponse,
    WeekActivityDay,
    WeekActivityStatus,
)

logger = logging.getLogger(__name__)


class StreakService(Commitable):
    """Service for managing course streaks and user dashboard statistics."""

    def __init__(
        self,
        session: AsyncSession,
        credit_service: CreditService,
    ):
        self.session = session
        self.credit_service = credit_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    def _get_local_date(self, dt: datetime, tz_name: str) -> date:
        """Convert a UTC datetime to a date in the given timezone."""
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("UTC")
        return dt.astimezone(tz).date()

    async def _upsert_daily_streak(
        self, user_id: int, course_id: int, streak_date: date
    ) -> CourseDailyStreak:
        result = await self.session.execute(
            select(CourseDailyStreak).where(
                col(CourseDailyStreak.user_id) == user_id,
                col(CourseDailyStreak.course_id) == course_id,
                col(CourseDailyStreak.streak_date) == streak_date,
            )
        )
        existing = result.scalar_one_or_none()
        if existing:
            if not existing.completed:
                existing.completed = True
                self.session.add(existing)
                await self.session.flush()
            return existing

        new_streak = CourseDailyStreak(
            user_id=user_id,
            course_id=course_id,
            streak_date=streak_date,
            completed=True,
        )
        self.session.add(new_streak)
        await self.session.flush()
        await self.session.refresh(new_streak)
        return new_streak

    async def log_progress_event(
        self,
        user_id: int,
        course_id: int,
        lesson_id: Optional[int],
        event_type: str,
        timezone_str: str = "UTC",
        progress_amount: float = 0.0,
    ) -> CourseProgressEvent:
        """Log a learning progress event and upsert the daily streak record."""
        now_utc = datetime.now(timezone.utc)
        local_today = self._get_local_date(now_utc, timezone_str)

        event = CourseProgressEvent(
            user_id=user_id,
            course_id=course_id,
            lesson_id=lesson_id,
            event_type=event_type,
            progress_amount=progress_amount,
            created_at=now_utc,
        )
        self.session.add(event)
        await self.session.flush()
        await self.session.refresh(event)

        await self._upsert_daily_streak(
            user_id=user_id, course_id=course_id, streak_date=local_today
        )

        stats = await self.calculate_streak_stats(
            user_id, course_id, "Course", timezone_str
        )
        if stats.current_streak > 0 and stats.current_streak % 7 == 0:
            idemp_key = f"streak_bonus_{user_id}_{course_id}_{local_today.isoformat()}"
            try:
                existing = await self.credit_service._get_by_idempotency_key(idemp_key)
                if not existing:
                    await self.credit_service.add_credits(
                        user_id=user_id,
                        amount=settings.STREAK_7_DAY_BONUS,
                        transaction_type=CreditTransactionType.BONUS,
                        description=f"Completed {stats.current_streak}-day streak!",
                        idempotency_key=idemp_key,
                    )
                    await self.credit_service.commit_all()

                    await event_bus.dispatch(
                        NotificationInAppPushEvent(
                            user_id=user_id,
                            title="Streak Bonus!",
                            message=f"You earned {settings.STREAK_7_DAY_BONUS} credits for a {stats.current_streak}-day streak!",
                            type="streak_bonus",
                            in_app_event=InAppEventType.INFO,
                            data={
                                "streak": stats.current_streak,
                                "credits": settings.STREAK_7_DAY_BONUS,
                            },
                        )
                    )
            except Exception as e:
                logger.warning(f"Failed to grant streak bonus: {e}")

        return event

    async def calculate_streak_stats(
        self, user_id: int, course_id: int, course_name: str, timezone_str: str = "UTC"
    ) -> CourseStreakResponse:
        """Calculate current streak, longest streak, and 7-day activity guide for a course."""
        now_utc = datetime.now(timezone.utc)
        local_today = self._get_local_date(now_utc, timezone_str)

        result = await self.session.execute(
            select(CourseDailyStreak)
            .where(
                col(CourseDailyStreak.user_id) == user_id,
                col(CourseDailyStreak.course_id) == course_id,
            )
            .order_by(col(CourseDailyStreak.streak_date).asc())
        )
        history = list(result.scalars().all())
        completed_dates = {h.streak_date for h in history if h.completed}

        current_streak = 0
        yesterday = local_today - timedelta(days=1)

        start_date = None
        if local_today in completed_dates:
            start_date = local_today
        elif yesterday in completed_dates:
            start_date = yesterday

        if start_date:
            curr = start_date
            while curr in completed_dates:
                current_streak += 1
                curr -= timedelta(days=1)

        longest_streak = 0
        if completed_dates:
            sorted_dates = sorted(list(completed_dates))
            temp_streak = 1
            longest_streak = 1
            for i in range(1, len(sorted_dates)):
                if sorted_dates[i] - sorted_dates[i - 1] == timedelta(days=1):
                    temp_streak += 1
                else:
                    temp_streak = 1
                longest_streak = max(longest_streak, temp_streak)

        week_activity: List[WeekActivityDay] = []
        for i in range(6, -1, -1):
            day = local_today - timedelta(days=i)
            day_str = day.isoformat()

            if day in completed_dates:
                day_status = WeekActivityStatus.COMPLETED
            elif day == local_today:
                day_status = WeekActivityStatus.TODAY_PENDING
            else:
                day_status = WeekActivityStatus.MISSED

            week_activity.append(WeekActivityDay(date=day_str, status=day_status))

        return CourseStreakResponse(
            course_id=course_id,
            course_name=course_name,
            current_streak=current_streak,
            longest_streak=longest_streak,
            week_activity=week_activity,
        )

    async def get_dashboard_stats(
        self, user_id: int, timezone_str: str = "UTC"
    ) -> DashboardStatsResponse:
        """Gather aggregated dashboard stats for the user."""
        uc_result = await self.session.execute(
            select(UserCourse)
            .where(col(UserCourse.user_id) == user_id)
            .limit(100)
        )
        user_courses = list(uc_result.scalars().all())
        total_courses = len(user_courses)

        completed_courses = sum(
            1 for uc in user_courses if uc.status == ProgressStatus.COMPLETED
        )

        now_utc = datetime.now(timezone.utc)
        cutoff_date = self._get_local_date(now_utc - timedelta(days=7), timezone_str)

        streaks_result = await self.session.execute(
            select(CourseDailyStreak).where(
                col(CourseDailyStreak.user_id) == user_id,
                col(CourseDailyStreak.streak_date) >= cutoff_date,
            )
        )
        all_streaks = list(streaks_result.scalars().all())
        active_courses = len({s.course_id for s in all_streaks if s.completed})

        total_progress = 0.0
        for uc in user_courses:
            if uc.status == ProgressStatus.COMPLETED:
                total_progress += 100.0
            elif uc.total_lessons > 0:
                percent = (uc.completed_lessons / uc.total_lessons) * 100.0
                total_progress += min(percent, 100.0)

        overall_progress = (total_progress / total_courses) if total_courses > 0 else 0.0

        return DashboardStatsResponse(
            total_courses=total_courses,
            active_courses=active_courses,
            completed_courses=completed_courses,
            overall_progress=round(overall_progress, 1),
        )
