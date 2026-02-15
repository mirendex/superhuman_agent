from __future__ import annotations

import json
from typing import Awaitable, Callable, Optional, Tuple

from src.prompts import get_prompt
from src.services.agent_response_processor import AgentResponseProcessor, TextResponse
from src.utils.logger import logger


async def process_user_text(agent, system_state_repo, text: str, progress_callback=None) -> TextResponse:
    response = await agent.run(text, progress_callback=progress_callback)
    return await AgentResponseProcessor.build_text_response(response, system_state_repo)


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
