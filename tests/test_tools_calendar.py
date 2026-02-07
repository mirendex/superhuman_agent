import pytest
import pendulum
from unittest.mock import patch, MagicMock
from src.tools.calendar_tools import GoogleCalendarManager

@pytest.fixture
def mock_calendar_service():
    """Mocks Google API Client."""
    with patch("src.tools.calendar_tools.GoogleAuthService") as mock_auth, \
         patch("src.tools.calendar_tools.build") as mock_build:
        
        mock_auth.get_credentials.return_value = MagicMock()
        service_mock = MagicMock()
        mock_build.return_value = service_mock
        
        # Reset singleton
        GoogleCalendarManager.reset_instance()
        manager = GoogleCalendarManager()
        
        yield manager, service_mock

@pytest.mark.asyncio
async def test_calendar_find_slots(mock_calendar_service):
    manager, service_mock = mock_calendar_service
    
    # Setup: 09:00-10:00 occupied.
    # User wants 60 mins in 'morning'.
    start_time = pendulum.parse("2024-01-01T09:00:00")
    end_time = pendulum.parse("2024-01-01T10:00:00")
    
    mock_event = {
        "start": {"dateTime": start_time.isoformat()},
        "end": {"dateTime": end_time.isoformat()}
    }
    
    # Mock list execution
    service_mock.events().list().execute.return_value = {"items": [mock_event]}
    
    result = await manager.find_slots({
        "date": "2024-01-01",
        "duration_minutes": 60,
        "part_of_day": "morning"
    })
    
    # Assert
    assert "✅ СЛОТЫ" in result
    # Should find slot starting after 10:00 + buffer (15m) = 10:15
    assert "10:15" in result

@pytest.mark.asyncio
async def test_create_event_auto_resolve(mock_calendar_service):
    manager, service_mock = mock_calendar_service
    
    # Scenario: User wants 10:00.
    # 10:00 is busy (Call 1).
    # 10:15 is free (Call 2).
    
    busy_event = {
        "start": {"dateTime": "2024-01-01T10:00:00+00:00"},
        "end": {"dateTime": "2024-01-01T10:30:00+00:00"}
    }
    
    # side_effect for sequential calls to list()
    # 1. Check original time -> Busy
    # 2. Check +15m -> Free (empty list)
    service_mock.events().list().execute.side_effect = [
        {"items": [busy_event]}, 
        {"items": []}
    ]
    
    result = await manager.create_event({
        "summary": "Meeting",
        "start_time": "2024-01-01T10:00:00",
        "duration_minutes": 30,
        "color_category": "work",
        "auto_resolve": True
    })
    
    assert "✅ Записано" in result
    assert "Сдвинуто" in result
    
    # Verify insert call
    service_mock.events().insert.assert_called_once()
    args = service_mock.events().insert.call_args[1]
    # Should be shifted to 10:15
    assert "10:15:00" in args['body']['start']['dateTime']