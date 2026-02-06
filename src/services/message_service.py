from __future__ import annotations

from src.services.agent_response_processor import AgentResponseProcessor, TextResponse


async def process_user_text(agent, system_state_repo, text: str, progress_callback=None) -> TextResponse:
    response = await agent.run(text, progress_callback=progress_callback)
    return await AgentResponseProcessor.build_text_response(response, system_state_repo)
