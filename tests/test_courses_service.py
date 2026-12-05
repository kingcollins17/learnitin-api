"""Tests for course generation service."""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from app.features.courses.services.course_generation_service import CourseGenerationService
from app.features.courses.schemas.course import (
    CourseGenerationRequest,
    CourseOutline,
    ModuleOverview,
    LessonOverview
)


class TestCourseService:
    """Test suite for course generation service."""
    
    @pytest.fixture
    def mock_ai_service(self):
        """Create a mock AI service."""
        return AsyncMock()
    
    @pytest.fixture
    def service(self, mock_ai_service):
        """Create a course generation service instance."""
        return CourseGenerationService(mock_ai_service)
    
    @pytest.mark.asyncio
    async def test_generate_courses_basic(self, service):
        """Test basic course generation."""
        request = CourseGenerationRequest(
            topic="Python Programming",
            level="beginner",
            duration_preference="4 weeks"
        )
        
        # Mock the LangChain service response
        mock_courses = [
            CourseOutline(
                title="Introduction to Python",
                description="Learn Python basics",
                duration="4 weeks",
                outline=[
                    ModuleOverview(
                        title="Getting Started",
                        description="Python fundamentals",
                        duration="1 week",
                        lessons=[
                            LessonOverview(
                                title="Variables and Data Types",
                                objectives=["Understand variables", "Learn data types"],
                                duration="2 hours",
                                credit_cost=0,
                                audio_credit_cost=0,
                                quiz_credit_cost=0,
                            )
                        ]
                    )
                ]
            )
        ]
        
        # We patch the ai_service invoke call directly
        with patch.object(service.ai_service, 'invoke', new_callable=AsyncMock) as mock_invoke:
            # Create a mock response object
            class MockResponse:
                courses = mock_courses
            
            mock_invoke.return_value = MockResponse()
            
            # Generate courses
            courses = await service.generate_courses(request)
            
            # Assertions
            assert len(courses) > 0
            assert isinstance(courses[0], CourseOutline)
            assert courses[0].title == "Introduction to Python"
            assert len(courses[0].outline) > 0
            assert len(courses[0].outline[0].lessons) > 0
    
    @pytest.mark.asyncio
    async def test_generate_courses_with_goals(self, service):
        """Test course generation with specific learning goals."""
        request = CourseGenerationRequest(
            topic="Data Science",
            level="intermediate",
            duration_preference="8 weeks",
            learning_goals=["Learn pandas", "Master visualization", "Understand statistics"]
        )
        
        mock_courses = [
            CourseOutline(
                title="Data Science Fundamentals",
                description="Comprehensive data science course",
                duration="8 weeks",
                outline=[
                    ModuleOverview(
                        title="Data Analysis with Pandas",
                        description="Master pandas library",
                        duration="2 weeks",
                        lessons=[
                            LessonOverview(
                                title="Introduction to Pandas",
                                objectives=["Learn DataFrame basics"],
                                duration="3 hours",
                                credit_cost=50,
                                audio_credit_cost=75,
                                quiz_credit_cost=35,
                            )
                        ]
                    )
                ]
            )
        ]
        
        with patch.object(service.ai_service, 'invoke', new_callable=AsyncMock) as mock_invoke:
            class MockResponse:
                courses = mock_courses
            
            mock_invoke.return_value = MockResponse()
            
            courses = await service.generate_courses(request)
            
            assert len(courses) > 0
            assert isinstance(courses[0], CourseOutline)
            
            # Verify that invoke was called with the correct arguments
            mock_invoke.assert_called_once()
            call_kwargs = mock_invoke.call_args.kwargs
            assert "system_prompt" in call_kwargs
            assert "user_prompt" in call_kwargs
            assert "response_schema" in call_kwargs
            
            # Check that learning goals are in the user prompt
            user_prompt = call_kwargs["user_prompt"]
            assert "pandas" in user_prompt.lower()
            assert "visualization" in user_prompt.lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "level, expected_credit_range, expected_audio_range",
        [
            ("beginner", "30-50", "40-60"),
            ("intermediate", "50-75", "70-100"),
            ("expert", "80-120", "100-150"),
        ],
    )
    async def test_generate_courses_level_credit_costs(
        self, service, level, expected_credit_range, expected_audio_range
    ):
        """Test that credit costs in prompts scale according to course difficulty level."""
        request = CourseGenerationRequest(
            topic="Machine Learning",
            level=level,
            duration_preference="4 weeks",
        )

        with patch.object(service.ai_service, 'invoke', new_callable=AsyncMock) as mock_invoke:
            class MockResponse:
                courses = []

            mock_invoke.return_value = MockResponse()

            await service.generate_courses(request)

            call_kwargs = mock_invoke.call_args.kwargs
            system_prompt = call_kwargs["system_prompt"]
            user_prompt = call_kwargs["user_prompt"]

            assert expected_credit_range in user_prompt
            assert expected_audio_range in user_prompt
            assert expected_credit_range in system_prompt
            assert expected_audio_range in system_prompt

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "topic",
        [
            "Virtual Assistance",
            "Social Media Management",
            "Digital Marketing",
            "Freelancing",
            "Canva and Graphic Design",
            "Excel",
            "Data Analysis",
            "AI for Beginners",
        ],
    )
    async def test_generate_recommended_free_courses(self, service, topic):
        """Test that recommended free courses include free course pricing instructions in prompts."""
        request = CourseGenerationRequest(
            topic=topic,
            level="beginner",
            duration_preference="4 weeks",
        )

        with patch.object(service.ai_service, 'invoke', new_callable=AsyncMock) as mock_invoke:
            class MockResponse:
                courses = []

            mock_invoke.return_value = MockResponse()

            await service.generate_courses(request)

            call_kwargs = mock_invoke.call_args.kwargs
            system_prompt = call_kwargs["system_prompt"]
            user_prompt = call_kwargs["user_prompt"]

            assert "recommended free courses" in system_prompt.lower()
            assert "free for the most part" in system_prompt.lower()
            assert "free for the most part" in user_prompt.lower()


