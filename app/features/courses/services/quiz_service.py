"""Business logic for Quizzes."""

import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlmodel import select

from app.features.courses.services.quiz_generation_service import QuizGenerationService
from app.core.models.quiz import Quiz, Question
from app.common.service import Commitable
from app.core.models.lesson import Lesson
from app.common.events import event_bus, QuizGeneratedEvent

logger = logging.getLogger(__name__)


class QuizService(Commitable):
    """Service for managing quiz generation and writes."""

    def __init__(
        self,
        session: AsyncSession,
        generation_service: QuizGenerationService,
    ):
        self.session = session
        self.generation_service = generation_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def generate_and_save_quiz(
        self, lesson: Lesson, question_count: int = 10
    ) -> Quiz:
        """Generate a quiz for a lesson, save it to database, and dispatch event."""
        logger.info(f"Generating quiz for lesson: {lesson.id}")

        quiz_data = await self.generation_service.generate_quiz(
            lesson=lesson, question_count=question_count
        )

        quiz = Quiz(
            lesson_id=lesson.id,
            duration=quiz_data.duration_seconds,
            passing_score=quiz_data.passing_score_ratio,
        )
        self.session.add(quiz)
        await self.session.flush()
        await self.session.refresh(quiz)

        assert quiz.id is not None
        for q_data in quiz_data.questions:
            question = Question(
                quiz_id=quiz.id,
                lesson_id=lesson.id,
                question=q_data.question,
                option_1=q_data.option_1,
                option_2=q_data.option_2,
                option_3=q_data.option_3,
                option_4=q_data.option_4,
                correct_option_index=q_data.correct_option_index,
                explanation=q_data.explanation,
            )
            self.session.add(question)

        await self.commit_all()

        quiz_id = quiz.id
        event_bus.dispatch(
            QuizGeneratedEvent(
                quiz_id=quiz_id,
                lesson_id=lesson.id,
                question_count=len(quiz_data.questions),
            )
        )

        result = await self.session.execute(
            select(Quiz).options(selectinload(Quiz.questions)).where(Quiz.id == quiz_id)  # type: ignore
        )
        final_quiz = result.scalar_one()
        return final_quiz
