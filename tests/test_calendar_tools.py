import pytest
import pendulum
from unittest.mock import MagicMock, patch, AsyncMock
from src.tools.calendar_tools import GoogleCalendarManager

# --- Fixtures ---

@pytest.fixture
def mock_calendar_service():
    """Mocks the Google API Service builder and auth."""
    with patch("src.tools.calendar_tools.GoogleAuthService") as mock_auth, \
         patch("src.tools.calendar_tools.build") as mock_build:
        
        # Setup Auth
        mock_auth.get_credentials.return_value = MagicMock()
        
        # Setup Service
        mock_service = MagicMock()
        mock_build.return_value = mock_service
        
        # Reset Singleton before each test
        GoogleCalendarManager.reset_instance()
        manager = GoogleCalendarManager()
        
        yield manager, mock_service

# --- Tests ---

@pytest.mark.asyncio
async def test_list_events_formatting(mock_calendar_service):
    manager, service = mock_calendar_service
    
    # Mock data from Google API
    mock_events = [
        {
            "id": "1",
            "summary": "Deep Work",
            "start": {"dateTime": "2024-01-01T09:00:00+00:00"},
            "end": {"dateTime": "2024-01-01T11:00:00+00:00"}
        },
        {
            "id": "2",
            "summary": "Lunch",
            "start": {"dateTime": "2024-01-01T13:00:00+00:00"},
            "end": {"dateTime": "2024-01-01T14:00:00+00:00"}
        }
    ]
    
    # Mock the execute chain
    service.events().list().execute.return_value = {"items": mock_events}
    
    # Run
    result = await manager.list_events("2024-01-01", days=1)
    
    # Assertions
    assert "Deep Work" in result
    assert "Lunch" in result
    assert "09:00-11:00" in result
    # Check if icons are applied based on keywords (Work -> 👔, Lunch -> 🍌)
    assert "👔" in result or "📌" in result

@pytest.mark.asyncio
async def test_find_slots_logic(mock_calendar_service):
    manager, service = mock_calendar_service
    
    # Scenario: 09:00-10:00 is busy. User wants 60 mins.
    # Should find slots after 10:00.
    mock_events = [
        {
            "start": {"dateTime": "2024-01-01T09:00:00+00:00"},
            "end": {"dateTime": "2024-01-01T10:00:00+00:00"}
        }
    ]
    service.events().list().execute.return_value = {"items": mock_events}
    
    args = {
        "date": "2024-01-01",
        "duration_minutes": 60,
        "part_of_day": "morning" # 06:00 - 12:00
    }
    
    result = await manager.find_slots(args)
    
    assert "✅ СЛОТЫ" in result
    # Expect a slot immediately after the meeting (plus buffer)
    # 10:00 + 15min buffer = 10:15
    assert "10:15 - 11:15" in result

@pytest.mark.asyncio
async def test_create_event_success(mock_calendar_service):
    manager, service = mock_calendar_service
    
    # Mock empty calendar (no conflicts)
    service.events().list().execute.return_value = {"items": []}
    
    args = {
        "summary": "Test Meeting",
        "start_time": "2024-01-01T15:00:00",
        "duration_minutes": 60,
        "color_category": "work",
        "auto_resolve": False
    }
    
    await manager.create_event(args)
    
    # Check if insert was called with correct body
    service.events().insert.assert_called_once()
    call_args = service.events().insert.call_args[1]
    body = call_args['body']
    
    assert body['summary'] == "Test Meeting"
    assert "2024-01-01T15:00:00" in body['start']['dateTime']
    assert "2024-01-01T16:00:00" in body['end']['dateTime']

@pytest.mark.asyncio
async def test_create_event_conflict_detection(mock_calendar_service):
    manager, service = mock_calendar_service
    
    # Mock existing event at requested time
    mock_events = [{
        "summary": "Existing",
        "start": {"dateTime": "2024-01-01T15:00:00+00:00"},
        "end": {"dateTime": "2024-01-01T16:00:00+00:00"}
    }]
    service.events().list().execute.return_value = {"items": mock_events}
    
    args = {
        "summary": "New Meeting",
        "start_time": "2024-01-01T15:15:00", # Overlap!
        "duration_minutes": 30,
        "color_category": "work",
        "auto_resolve": False # Don't move, just report error
    }
    
    result = await manager.create_event(args)
    
    # Should return error message json
    assert "status" in result and "error" in result
    assert "Конфликт" in result

@pytest.mark.asyncio
async def test_create_event_auto_resolve(mock_calendar_service):
    manager, service = mock_calendar_service
    
    # Complex mock: 
    # 1. First call (check 15:00): Conflict
    # 2. Second call (check 15:15): Conflict
    # 3. Third call (check 15:30): Free
    
    conflict_event = {
        "summary": "Busy",
        "start": {"dateTime": "2024-01-01T15:00:00+00:00"},
        "end": {"dateTime": "2024-01-01T15:30:00+00:00"}
    }
    
    # side_effect allows returning different values for sequential calls
    service.events().list().execute.side_effect = [
        {"items": [conflict_event]}, # 15:00 - Conflict
        {"items": [conflict_event]}, # 15:15 - Conflict
        {"items": []}                # 15:30 - Free!
    ]
    
    args = {
        "summary": "Flexible Meeting",
        "start_time": "2024-01-01T15:00:00",
        "duration_minutes": 30,
        "color_category": "work",
        "auto_resolve": True
    }
    
    result = await manager.create_event(args)
    
    assert "✅ Записано" in result
    assert "Сдвинуто" in result
    
    # Verify the final insert call
    service.events().insert.assert_called_once()
    body = service.events().insert.call_args[1]['body']
    # Should be shifted to 15:30
    assert "15:30:00" in body['start']['dateTime']


@pytest.mark.asyncio
async def test_create_event_date_only_becomes_all_day(mock_calendar_service):
    manager, service = mock_calendar_service

    service.events().list().execute.return_value = {"items": []}

    args = {
        "summary": "Holiday",
        "start_time": "2024-01-01",
        "color_category": "rest",
        "auto_resolve": True
    }

    result = await manager.create_event(args)

    assert "весь день" in result.lower()
    service.events().insert.assert_called_once()
    body = service.events().insert.call_args[1]['body']
    assert body['start']['date'] == "2024-01-01"
    assert body['end']['date'] == "2024-01-02"
    assert 'dateTime' not in body['start']

@pytest.mark.asyncio
async def test_shift_day_schedule(mock_calendar_service):
    manager, service = mock_calendar_service
    
    mock_events = [{
        "id": "evt1",
        "start": {"dateTime": "2024-01-01T10:00:00+00:00"},
        "end": {"dateTime": "2024-01-01T11:00:00+00:00"}
    }]
    service.events().list().execute.return_value = {"items": mock_events}
    
    # Shift from Jan 1 to Jan 2
    args = {
        "source_date": "2024-01-01",
        "target_date": "2024-01-02"
    }
    
    await manager.shift_day_tool(args)
    
    # Check if batch update was created
    service.new_batch_http_request.assert_called()


@pytest.mark.asyncio
async def test_update_event_only_end_time_merges_with_existing_start(mock_calendar_service):
    manager, service = mock_calendar_service

    service.events().get().execute.return_value = {
        "id": "evt1",
        "summary": "Focus",
        "start": {"dateTime": "2024-01-01T10:00:00+00:00"},
        "end": {"dateTime": "2024-01-01T11:00:00+00:00"},
    }

    result = await manager.update_event({
        "event_id": "evt1",
        "end_time": "2024-01-01T12:00:00",
    })

    assert "обновлено" in result
    service.events().patch.assert_called_once()
    patch_body = service.events().patch.call_args[1]["body"]
    assert "2024-01-01T10:00:00" in patch_body["start"]["dateTime"]
    assert "2024-01-01T12:00:00" in patch_body["end"]["dateTime"]


@pytest.mark.asyncio
async def test_update_event_rejects_invalid_end_before_start(mock_calendar_service):
    manager, service = mock_calendar_service

    service.events().get().execute.return_value = {
        "id": "evt1",
        "summary": "Focus",
        "start": {"dateTime": "2024-01-01T10:00:00+00:00"},
        "end": {"dateTime": "2024-01-01T11:00:00+00:00"},
    }

    result = await manager.update_event({
        "event_id": "evt1",
        "end_time": "2024-01-01T09:00:00",
    })

    assert "не может быть раньше" in result
    service.events().patch.assert_not_called()