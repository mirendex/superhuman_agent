import pytest
from unittest.mock import AsyncMock
from src.agents.strategist import StrategistAgent, GoalHierarchy

@pytest.mark.asyncio
async def test_strategist_hierarchy_generation(container):
    strategist = StrategistAgent(container)
    
    # Mock LLM structured output
    mock_hierarchy = GoalHierarchy(
        main_goal="Learn Python",
        pillars=[{"category_name": "Basics", "objectives": []}]
    )
    strategist.llm.create = AsyncMock(return_value=mock_hierarchy)
    
    result = await strategist._gen_hierarchy("Learn Python")
    assert result.main_goal == "Learn Python"
    
@pytest.mark.asyncio
async def test_strategist_clean_json_legacy():
    # Test JSON cleaning utility
    dirty = "```json\n{\"key\": \"value\"}\n```"
    clean = StrategistAgent._clean_json(dirty)
    assert clean == '{"key": "value"}'