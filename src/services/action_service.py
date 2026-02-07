from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class PendingActionData:
    id: int
    user_id: str
    batch_id: str | None
    tool_name: str
    tool_args: dict
    preview_text: str


@dataclass
class ExecutedActionResult:
    tool_name: str
    tool_output: str


@dataclass
class CancelledActionResult:
    tool_name: str
    preview_text: str
    existed: bool


async def load_pending_action(pending_actions_repo, action_id: int) -> Optional[PendingActionData]:
    action = await pending_actions_repo.get_action(action_id)
    if not action:
        return None
    return action


async def execute_action(agent, pending_actions_repo, action: PendingActionData) -> ExecutedActionResult:
    result_obj = await agent.tool_executor.execute(
        action.tool_name,
        action.tool_args,
        bypass_safety=True,
    )
    await pending_actions_repo.delete_action(action.id)
    return ExecutedActionResult(tool_name=action.tool_name, tool_output=result_obj.result)


async def cancel_pending_action(pending_actions_repo, action_id: int) -> CancelledActionResult:
    action = await load_pending_action(pending_actions_repo, action_id)
    if action:
        await pending_actions_repo.delete_action(action_id)
        return CancelledActionResult(
            tool_name=action.tool_name,
            preview_text=action.preview_text,
            existed=True,
        )
    return CancelledActionResult(tool_name="unknown", preview_text="", existed=False)
