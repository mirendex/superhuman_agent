from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_APPROVAL_TAG_PATTERN = re.compile(r"\[APPROVAL_REQUIRED:([\d,]+)(?:;BATCH:([A-Za-z0-9_-]+))?\]")


@dataclass
class ParsedAgentResponse:
    response: str
    approval_action_ids: Optional[list[int]] = None
    approval_batch_id: Optional[str] = None


@dataclass
class TextResponse:
    response: str
    approval_action_ids: Optional[list[int]] = None
    approval_batch_id: Optional[str] = None
    planning_phase: Optional[str] = None


class AgentResponseProcessor:
    @staticmethod
    def parse_approval_tag(response: str) -> ParsedAgentResponse:
        match = _APPROVAL_TAG_PATTERN.search(response)
        if not match:
            return ParsedAgentResponse(response=response)

        action_ids = [int(x) for x in match.group(1).split(",") if x.strip()]
        batch_id = match.group(2)
        cleaned_response = response.replace(match.group(0), "").strip()
        # Отдельные сообщения с подтверждением будут отправлены хендлером.
        return ParsedAgentResponse(
            response=cleaned_response,
            approval_action_ids=action_ids,
            approval_batch_id=batch_id,
        )

    @staticmethod
    async def build_text_response(response: str, system_state_repo) -> TextResponse:
        parsed = AgentResponseProcessor.parse_approval_tag(response)
        if parsed.approval_action_ids:
            return TextResponse(
                response=parsed.response,
                approval_action_ids=parsed.approval_action_ids,
                approval_batch_id=parsed.approval_batch_id,
            )

        planning_phase = await system_state_repo.get_state("planning_phase", "IDLE")
        if planning_phase != "IDLE":
            return TextResponse(response=parsed.response, planning_phase=planning_phase)

        return TextResponse(response=parsed.response)
