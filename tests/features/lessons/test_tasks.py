import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from app.features.courses.tasks.lesson_tasks import generate_audio_background
from app.common.events import LogEvent, LogLevel


@pytest.mark.asyncio
async def test_generate_audio_background_error_handling():
    # Arrange
    lesson_id = 999
    user_id = 123

    session = MagicMock()
    session.get = AsyncMock(side_effect=ValueError("Test database error"))

    # We patch event_bus.dispatch to track calls
    with patch(
        "app.features.courses.tasks.lesson_tasks.event_bus.dispatch",
        new_callable=AsyncMock,
    ) as mock_dispatch:
        # Act
        await generate_audio_background(
            lesson_id=lesson_id,
            session=session,
            user_id=user_id,
        )

        # Assert
        assert mock_dispatch.call_count == 1

        log_event_call = mock_dispatch.call_args_list[0][0][0]
        assert isinstance(log_event_call, LogEvent)
        assert log_event_call.level == LogLevel.ERROR
        assert "Failed to generate audio for lesson 999" in log_event_call.message
        assert log_event_call.data is not None
        assert log_event_call.data["lesson_id"] == lesson_id
        assert log_event_call.data["user_id"] == user_id
        assert log_event_call.data["error"] == "Test database error"
        assert "traceback" in log_event_call.data["stacktrace"].lower()
