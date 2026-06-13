from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional, Tuple

from src.keyboards import get_confirmation_keyboard, get_planning_keyboard
from src.prompts import get_prompt
from src.services.agent_response_processor import AgentResponseProcessor, TextResponse
from src.utils.html_cleaner import sanitize_html
from src.utils.logger import logger

if TYPE_CHECKING:
    from src.database.repositories import (
        PendingActionsRepository,
        SystemStateRepository,
        MessagesRepository,
    )


async def process_user_text(
    agent: Any, system_state_repo: Any, text: str, progress_callback: Callable | None = None
) -> TextResponse:
    """Process user text input through the agent pipeline.
    
    Args:
        agent: The LifeOS agent instance.
        system_state_repo: System state repository.
        text: User input text.
        progress_callback: Optional callback for progress updates.
        
    Returns:
        TextResponse with agent's response and action items.
    """
    response = await agent.run(text, progress_callback=progress_callback)
    return await AgentResponseProcessor.build_text_response(response, system_state_repo)


async def resolve_text_response(
    result: TextResponse,
    *,
    pending_actions_repo: PendingActionsRepository,
    system_state_repo: SystemStateRepository,
) -> tuple[str, Any]:
    """Convert a TextResponse into (response_text, keyboard) ready for Telegram.
    
    Args:
        result: TextResponse from the agent.
        pending_actions_repo: Repository for pending actions.
        system_state_repo: Repository for system state.
        
    Returns:
        Tuple of (response_text, keyboard) for Telegram.
    """
    keyboard = None
    response_text = result.response

    if result.approval_action_ids:
        first_id = result.approval_action_ids[0]
        remaining_ids = result.approval_action_ids[1:]
        action = await pending_actions_repo.get_action(first_id)
        preview = sanitize_html(action.preview_text) if action else "Draft created."

        if result.response.strip():
            response_text = f"{result.response}\n\n{preview}\n\n❓ <b>Confirmation required:</b>"
        else:
            response_text = f"{preview}\n\n❓ <b>Confirmation required:</b>"

        keyboard = get_confirmation_keyboard(first_id)

        if result.approval_batch_id and remaining_ids:
            await system_state_repo.set_state(
                f"approval_queue:{result.approval_batch_id}",
                json.dumps(remaining_ids, ensure_ascii=False),
            )
    elif result.planning_phase:
        show_approve = result.planning_phase != "PHASE_0_INTERVIEW"
        keyboard = get_planning_keyboard(show_approve=show_approve)

    return response_text, keyboard


async def compress_history(
    *,
    messages_repo,
    llm_client,
    model: str,
    keep_recent: int,
    get_last_summary_fact: Callable[[], Awaitable[Optional[Tuple[int, str]]]],
    save_summary_fact: Callable[[str], Awaitable[None]],
    delete_summary_fact: Callable[[int], Awaitable[None]],
) -> bool:
    total_msgs = await messages_repo.get_message_count()
    if total_msgs <= keep_recent + 2:
        return False

    all_msgs = await messages_repo.get_all_messages()
    to_compress = all_msgs[:-keep_recent]

    if len(to_compress) < 2:
        return False

    ids_to_delete = [m.id for m in to_compress]
    conversation_lines = []
    for m in to_compress:
        try:
            data = json.loads(m.content_json)
            role = data.get("role", "unknown")
            content = data.get("content", "")
        except Exception:
            role = "unknown"
            content = m.content_json or ""
        conversation_lines.append(f"{role}: {content}")

    conversation_text = "\n".join(conversation_lines)

    old_summary = await get_last_summary_fact()
    old_summary_text = old_summary[1] if old_summary else "No previous history."
    old_summary_id = old_summary[0] if old_summary else None

    try:
        prompt = get_prompt(
            "message_service.history_compression_prompt",
            old_summary=old_summary_text,
            new_messages=conversation_text,
        )
        system_prompt = get_prompt("message_service.history_compression_system")

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ]

        if hasattr(llm_client, "create_text"):
            new_summary = (await llm_client.create_text(
                messages=messages,
                model=model,
                temperature=0.2,
                max_tokens=600,
            )).strip()
        else:
            resp = await llm_client.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=600,
            )
            new_summary = resp.choices[0].message.content.strip()
    except Exception as e:
        logger.warning("LLM error during history compression", error=str(e))
        return False

    if old_summary_id:
        await delete_summary_fact(old_summary_id)

    await messages_repo.delete_messages_by_ids(ids_to_delete)
    await save_summary_fact(new_summary)

    logger.info(
        "History compressed (Rolling Update)",
        msgs_deleted=len(to_compress),
        old_len=len(old_summary_text),
        new_len=len(new_summary),
    )
    return True
