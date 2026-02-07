import pytest

from src.services.agent_response_processor import AgentResponseProcessor


def test_parse_approval_tag_no_match():
    response = "Все готово, продолжаем."
    parsed = AgentResponseProcessor.parse_approval_tag(response)
    assert parsed.response == response
    assert parsed.approval_action_ids is None
    assert parsed.approval_batch_id is None


def test_parse_approval_tag_with_batch():
    response = "Сделано [APPROVAL_REQUIRED:12,34;BATCH:abc-1]"
    parsed = AgentResponseProcessor.parse_approval_tag(response)
    assert parsed.response == "Сделано"
    assert parsed.approval_action_ids == [12, 34]
    assert parsed.approval_batch_id == "abc-1"


@pytest.mark.asyncio
async def test_build_text_response_with_approval():
    class DummyStateRepo:
        async def get_state(self, *args, **kwargs):
            raise AssertionError("Should not be called when approval tag exists")

    response = "Готово [APPROVAL_REQUIRED:7]"
    result = await AgentResponseProcessor.build_text_response(response, DummyStateRepo())

    assert result.response == "Готово"
    assert result.approval_action_ids == [7]
    assert result.approval_batch_id is None
    assert result.planning_phase is None


@pytest.mark.asyncio
async def test_build_text_response_with_planning_phase():
    class DummyStateRepo:
        async def get_state(self, *args, **kwargs):
            return "PHASE_1"

    response = "Ответ без тега"
    result = await AgentResponseProcessor.build_text_response(response, DummyStateRepo())

    assert result.response == response
    assert result.planning_phase == "PHASE_1"


@pytest.mark.asyncio
async def test_build_text_response_idle():
    class DummyStateRepo:
        async def get_state(self, *args, **kwargs):
            return "IDLE"

    response = "Просто текст"
    result = await AgentResponseProcessor.build_text_response(response, DummyStateRepo())

    assert result.response == response
    assert result.planning_phase is None