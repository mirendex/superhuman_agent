import base64
import sys
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from src.services.voice_service import VoiceService, MAX_VOICE_SECONDS, _MIME_TO_FORMAT


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_response(text: str) -> MagicMock:
    msg = MagicMock()
    msg.content = text
    choice = MagicMock()
    choice.message = msg
    resp = MagicMock()
    resp.choices = [choice]
    return resp


def _make_service(response_text: str = "ok") -> tuple[VoiceService, AsyncMock]:
    client = AsyncMock()
    client.chat.completions.create = AsyncMock(return_value=_mock_response(response_text))
    return VoiceService(client=client), client


# ---------------------------------------------------------------------------
# transcribe — trimming behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_short_voice_no_trim():
    service, client = _make_service("Hello world")
    audio = b"fake_ogg"

    result = await service.transcribe(audio, duration_seconds=30, mime_type="audio/ogg")

    assert result == "Hello world"
    client.chat.completions.create.assert_called_once()
    content = client.chat.completions.create.call_args[1]["messages"][0]["content"]
    audio_part = next(p for p in content if p["type"] == "input_audio")
    assert audio_part["input_audio"]["data"] == base64.b64encode(audio).decode()


@pytest.mark.asyncio
async def test_long_voice_triggers_trim():
    service, client = _make_service("Trimmed")
    trimmed = b"trimmed_bytes"

    with patch.object(service, "_trim_audio", return_value=trimmed) as mock_trim:
        result = await service.transcribe(b"long_audio", duration_seconds=90, mime_type="audio/ogg")
        mock_trim.assert_called_once_with(b"long_audio", MAX_VOICE_SECONDS)

    assert result == "Trimmed"
    content = client.chat.completions.create.call_args[1]["messages"][0]["content"]
    audio_part = next(p for p in content if p["type"] == "input_audio")
    assert audio_part["input_audio"]["data"] == base64.b64encode(trimmed).decode()


@pytest.mark.asyncio
async def test_exact_limit_not_trimmed():
    """duration == MAX_VOICE_SECONDS must NOT trigger a trim."""
    service, _ = _make_service()

    with patch.object(service, "_trim_audio") as mock_trim:
        await service.transcribe(b"audio", duration_seconds=MAX_VOICE_SECONDS)

    mock_trim.assert_not_called()


@pytest.mark.asyncio
async def test_zero_duration_not_trimmed():
    """duration=0 (unknown) must NOT trigger a trim."""
    service, _ = _make_service()

    with patch.object(service, "_trim_audio") as mock_trim:
        await service.transcribe(b"audio", duration_seconds=0)

    mock_trim.assert_not_called()


@pytest.mark.asyncio
async def test_response_is_stripped():
    service, _ = _make_service("  spaces around  ")
    result = await service.transcribe(b"audio", duration_seconds=10)
    assert result == "spaces around"


# ---------------------------------------------------------------------------
# transcribe — MIME → format mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mime_type,expected_fmt",
    [
        ("audio/ogg", "ogg"),
        ("audio/mpeg", "mp3"),
        ("audio/oga", "ogg"),
        ("audio/opus", "ogg"),
        ("audio/wav", "wav"),
        ("audio/flac", "flac"),
        ("audio/x-m4a", "mp4"),
    ],
)
async def test_mime_type_mapping(mime_type: str, expected_fmt: str):
    service, client = _make_service()

    await service.transcribe(b"audio", duration_seconds=10, mime_type=mime_type)

    content = client.chat.completions.create.call_args[1]["messages"][0]["content"]
    audio_part = next(p for p in content if p["type"] == "input_audio")
    assert audio_part["input_audio"]["format"] == expected_fmt


# ---------------------------------------------------------------------------
# transcribe — API payload structure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_call_uses_correct_model():
    service, client = _make_service()
    service._model = "test/model"

    await service.transcribe(b"audio", duration_seconds=5)

    assert client.chat.completions.create.call_args[1]["model"] == "test/model"


@pytest.mark.asyncio
async def test_api_call_temperature_zero():
    service, client = _make_service()

    await service.transcribe(b"audio", duration_seconds=5)

    assert client.chat.completions.create.call_args[1]["temperature"] == 0


@pytest.mark.asyncio
async def test_api_payload_has_text_prompt():
    service, client = _make_service()

    await service.transcribe(b"audio", duration_seconds=5)

    content = client.chat.completions.create.call_args[1]["messages"][0]["content"]
    text_parts = [p for p in content if p["type"] == "text"]
    assert text_parts, "Expected a text prompt in the content"
    assert "transcribe" in text_parts[0]["text"].lower()


# ---------------------------------------------------------------------------
# _trim_audio — fallback behaviour
# ---------------------------------------------------------------------------


def test_trim_audio_fallback_on_pydub_import_error():
    """If pydub is not installed, original bytes are returned."""
    service = VoiceService(client=MagicMock())
    original = b"original_audio"

    with patch.dict(sys.modules, {"pydub": None}):
        result = service._trim_audio(original, 60)

    assert result == original


def test_trim_audio_fallback_on_segment_error():
    """If AudioSegment.from_file raises, original bytes are returned."""
    service = VoiceService(client=MagicMock())
    original = b"bad_audio"

    mock_pydub = MagicMock()
    mock_pydub.AudioSegment.from_file.side_effect = Exception("decode error")
    with patch.dict(sys.modules, {"pydub": mock_pydub}):
        result = service._trim_audio(original, 60)

    assert result == original


def test_trim_audio_calls_export_with_ogg_opus():
    """When pydub works, export is called with ogg/libopus."""
    service = VoiceService(client=MagicMock())

    mock_sliced = MagicMock()
    mock_sliced.export = MagicMock(side_effect=lambda buf, **kw: buf.write(b"trimmed"))
    mock_segment = MagicMock()
    mock_segment.__getitem__ = MagicMock(return_value=mock_sliced)

    mock_pydub = MagicMock()
    mock_pydub.AudioSegment.from_file.return_value = mock_segment
    with patch.dict(sys.modules, {"pydub": mock_pydub}):
        result = service._trim_audio(b"valid_audio", 60)

    mock_sliced.export.assert_called_once()
    _, kwargs = mock_sliced.export.call_args
    assert kwargs.get("format") == "ogg"
    assert kwargs.get("codec") == "libopus"
    assert result == b"trimmed"


# ---------------------------------------------------------------------------
# resolve_text_response helper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_plain_response():
    from src.services.message_service import resolve_text_response
    from src.services.agent_response_processor import TextResponse

    result = TextResponse(response="Simple answer")
    pending_repo = AsyncMock()
    system_state_repo = AsyncMock()

    text, keyboard = await resolve_text_response(
        result, pending_actions_repo=pending_repo, system_state_repo=system_state_repo
    )

    assert text == "Simple answer"
    assert keyboard is None
    pending_repo.get_action.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_approval_response():
    from src.services.message_service import resolve_text_response
    from src.services.agent_response_processor import TextResponse

    result = TextResponse(response="Done.", approval_action_ids=[42])
    action = MagicMock()
    action.preview_text = "<b>Preview</b>"
    pending_repo = AsyncMock()
    pending_repo.get_action = AsyncMock(return_value=action)
    system_state_repo = AsyncMock()

    text, keyboard = await resolve_text_response(
        result, pending_actions_repo=pending_repo, system_state_repo=system_state_repo
    )

    assert "Done." in text
    assert "Confirmation required" in text
    assert keyboard is not None
    pending_repo.get_action.assert_called_once_with(42)


@pytest.mark.asyncio
async def test_resolve_planning_phase_response():
    from src.services.message_service import resolve_text_response
    from src.services.agent_response_processor import TextResponse

    result = TextResponse(response="Planning...", planning_phase="PHASE_1")
    pending_repo = AsyncMock()
    system_state_repo = AsyncMock()

    text, keyboard = await resolve_text_response(
        result, pending_actions_repo=pending_repo, system_state_repo=system_state_repo
    )

    assert text == "Planning..."
    assert keyboard is not None


@pytest.mark.asyncio
async def test_resolve_approval_queues_remaining_ids():
    from src.services.message_service import resolve_text_response
    from src.services.agent_response_processor import TextResponse
    import json

    result = TextResponse(
        response="",
        approval_action_ids=[1, 2, 3],
        approval_batch_id="batch-abc",
    )
    action = MagicMock()
    action.preview_text = "Preview"
    pending_repo = AsyncMock()
    pending_repo.get_action = AsyncMock(return_value=action)
    system_state_repo = AsyncMock()

    await resolve_text_response(
        result, pending_actions_repo=pending_repo, system_state_repo=system_state_repo
    )

    system_state_repo.set_state.assert_called_once_with(
        "approval_queue:batch-abc",
        json.dumps([2, 3], ensure_ascii=False),
    )
