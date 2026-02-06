from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_APPROVAL_TAG_PATTERN = re.compile(r"\[APPROVAL_REQUIRED:(\d+)\]")


@dataclass
class ParsedAgentResponse:
    response: str
    approval_action_id: Optional[int] = None


@dataclass
class TextResponse:
    response: str
    approval_action_id: Optional[int] = None
    planning_phase: Optional[str] = None


class AgentResponseProcessor:
    @staticmethod
    def parse_approval_tag(response: str) -> ParsedAgentResponse:
        match = _APPROVAL_TAG_PATTERN.search(response)
        if not match:
            return ParsedAgentResponse(response=response)

        action_id = int(match.group(1))
        cleaned_response = response.replace(match.group(0), "").strip()
        cleaned_response += "\n\n❓ <b>Требуется подтверждение:</b>"
        return ParsedAgentResponse(response=cleaned_response, approval_action_id=action_id)

    @staticmethod
    async def build_text_response(response: str, system_state_repo) -> TextResponse:
        parsed = AgentResponseProcessor.parse_approval_tag(response)
        if parsed.approval_action_id is not None:
            return TextResponse(
                response=parsed.response,
                approval_action_id=parsed.approval_action_id,
            )

        planning_phase = await system_state_repo.get_state("planning_phase", "IDLE")
        if planning_phase != "IDLE":
            return TextResponse(response=parsed.response, planning_phase=planning_phase)

        return TextResponse(response=parsed.response)
