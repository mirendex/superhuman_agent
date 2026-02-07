import re
import json
from loguru import logger
from aiogram import Router, F
from aiogram.types import CallbackQuery

from src.callback_data import ActionCallback
from src.infrastructure.container import get_container
from src.services.action_service import load_pending_action, execute_action, cancel_pending_action
from src.utils.ux import continue_in_same_message
from src.keyboards import get_confirmation_keyboard


async def _load_approval_queue(system_state_repo, batch_id: str) -> list[int]:
    raw_state = await system_state_repo.get_state(f"approval_queue:{batch_id}", "[]")
    try:
        data = json.loads(raw_state) if raw_state else []
    except json.JSONDecodeError:
        data = []
    return [int(x) for x in data if str(x).isdigit()]


async def _save_approval_queue(system_state_repo, batch_id: str, queue: list[int]) -> None:
    if queue:
        await system_state_repo.set_state(
            f"approval_queue:{batch_id}",
            json.dumps(queue, ensure_ascii=False),
        )
    else:
        await system_state_repo.set_state(f"approval_queue:{batch_id}", "")


def _format_preview_inline(preview: str) -> str:
    if not preview:
        return ""
    title_match = re.search(r"📝\s*(.+)", preview)
    time_match = re.search(r"🕒\s*(.+)", preview)
    title = title_match.group(1).strip() if title_match else ""
    time_range = time_match.group(1).strip() if time_match else ""
    if title and time_range:
        return f"{title} на {time_range}"
    if title:
        return title
    return preview.splitlines()[0].strip()


def _build_status_line(tool_name: str, preview: str, action: str) -> str:
    label = _format_preview_inline(preview) or tool_name
    if action == "cancel":
        return f"❌ Отменено: {label}"

    if "create" in tool_name:
        verb = "Создано"
    elif "update" in tool_name or "batch" in tool_name or "shift" in tool_name:
        verb = "Отредактировано"
    elif "delete" in tool_name:
        verb = "Удалено"
    else:
        verb = "Подтверждено"

    return f"✅ {verb}: {label}"


def _append_status(base_text: str, status_line: str) -> str:
    if not base_text:
        return status_line
    return f"{base_text}\n{status_line}"

router = Router()


@router.callback_query(ActionCallback.filter(F.action == "confirm"))
async def handle_action_confirm(
    callback: CallbackQuery,
    callback_data: ActionCallback
):
    container = get_container()
    pending_actions_repo = container.pending_actions_repo
    agent = container.core_agent

    action_id = callback_data.action_id

    pending_action = await load_pending_action(pending_actions_repo, action_id)
    if not pending_action:
        await callback.answer("⚠️ Действие устарело", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return

    # Убираем кнопки
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Принято, выполняю...", show_alert=False)

    try:
        result = await execute_action(agent, pending_actions_repo, pending_action)
        tool_output = result.tool_output

        if len(tool_output) > 200 and "\n" in tool_output:
            summary_line = tool_output.split("\n")[0]
            tool_output = f"{summary_line}..."

        # Сохраняем предыдущие статусы/подтверждения в сообщении
        current_html = callback.message.html_text or callback.message.text or ""
        current_html = re.sub(r'\[APPROVAL_REQUIRED:\d+\]', '', current_html)
        current_html = current_html.replace("\n\n❓ <b>Требуется подтверждение:</b>", "")

        preview_text = pending_action.preview_text
        cleaned_html = current_html.replace("\n\n❓ <b>Требуется подтверждение:</b>", "")
        cleaned_html = re.sub(r"^✅\s*Записано:.*(?:\n|$)", "", cleaned_html, flags=re.MULTILINE)
        cleaned_html = re.sub(r"^❌\s*Действие .* отменено\.?\s*(?:\n|$)", "", cleaned_html, flags=re.MULTILINE)
        if preview_text and preview_text in cleaned_html:
            base_text = cleaned_html.replace(preview_text, "").strip()
        else:
            # Fallback: удаляем блок черновика по заголовку, если точное совпадение не найдено
            draft_patterns = [
                r"✏️\s*<b>Редактирование события</b>\n.*?(?=\n\n|\Z)",
                r"🗑️\s*<b>Удаление события</b>\n.*?(?=\n\n|\Z)",
                r"📅\s*<b>Черновик события</b>\n.*?(?=\n\n|\Z)",
                r"📝\s*<b>Черновик задачи</b>\n.*?(?=\n\n|\Z)",
                r"✏️\s*<b>Обновление задачи</b>\n.*?(?=\n\n|\Z)",
            ]
            cleaned_block = cleaned_html
            for pattern in draft_patterns:
                cleaned_block = re.sub(pattern, "", cleaned_block, flags=re.DOTALL)
            base_text = re.sub(r"\n{3,}", "\n\n", cleaned_block).strip()

        status_line = _build_status_line(result.tool_name, preview_text, "confirm")
        new_base_text = _append_status(base_text, status_line)

        system_injection = (
            f"SYSTEM_EVENT: User CONFIRMED action '{result.tool_name}'. "
            f"The following result is ALREADY displayed to the user: '{tool_output}'. "
            f"🛑 IMPORTANT: The user already sees the '✅ Success' message. "
            f"DO NOT start your response with '✅', 'Done', 'OK' or similar confirmations. "
            f"DO NOT repeat that the event was updated. "
            f"Start DIRECTLY with the next step, context, or question."
        )

        batch_id = pending_action.batch_id
        if batch_id:
            system_state_repo = container.system_state_repo
            state_key = f"approval_batch:{batch_id}"
            raw_state = await system_state_repo.get_state(state_key, "{}")
            try:
                state = json.loads(raw_state) if raw_state else {}
            except json.JSONDecodeError:
                state = {}

            approved = state.get("approved", [])
            approved.append({
                "id": pending_action.id,
                "tool": result.tool_name,
                "preview": pending_action.preview_text,
                "result": tool_output,
            })
            state["approved"] = approved
            state.setdefault("rejected", [])
            await system_state_repo.set_state(state_key, json.dumps(state, ensure_ascii=False))

            queue = await _load_approval_queue(system_state_repo, batch_id)
            next_action = None
            while queue and not next_action:
                next_id = queue.pop(0)
                next_action = await pending_actions_repo.get_action(next_id)

            await _save_approval_queue(system_state_repo, batch_id, queue)

            if next_action:
                next_text = (
                    f"{new_base_text}\n\n{next_action.preview_text}"
                    "\n\n❓ <b>Требуется подтверждение:</b>"
                )
                await callback.message.edit_text(next_text, parse_mode="HTML")
                await callback.message.edit_reply_markup(
                    reply_markup=get_confirmation_keyboard(next_action.id)
                )
                return

            system_injection = (
                "SYSTEM_EVENT: Approval batch completed. "
                f"Approved: {state.get('approved', [])}. Rejected: {state.get('rejected', [])}. "
                "Continue the original task and reference this summary. "
                "Do NOT output an extra confirmation line like '✅ ... подтверждена'. "
                "Do NOT re-attempt to schedule or modify any rejected items unless the user explicitly asks."
            )
            await system_state_repo.set_state(state_key, "")
            await continue_in_same_message(callback.message, new_base_text, system_injection)
        else:
            await continue_in_same_message(callback.message, new_base_text, system_injection)

    except Exception as e:
        logger.error(f"Execution error: {e}")
        current_html = callback.message.html_text or callback.message.text
        await callback.message.edit_text(f"{current_html}\n\n❌ <b>Ошибка:</b> {e}")


@router.callback_query(ActionCallback.filter(F.action == "cancel"))
async def handle_action_cancel(
    callback: CallbackQuery,
    callback_data: ActionCallback
):
    container = get_container()
    pending_actions_repo = container.pending_actions_repo

    # Убираем кнопки, чтобы избежать повторных нажатий
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    action_id = callback_data.action_id

    pending_action = await load_pending_action(pending_actions_repo, action_id)
    batch_id = pending_action.batch_id if pending_action else None
    cancel_result = await cancel_pending_action(pending_actions_repo, action_id)
    tool_name = cancel_result.tool_name
    preview_text = cancel_result.preview_text
    await callback.answer("Отменено")

    # Получаем текст
    current_html = callback.message.html_text or callback.message.text
    current_html = re.sub(r'\[APPROVAL_REQUIRED:\d+\]', '', current_html)
    current_html = current_html.replace("\n\n❓ <b>Требуется подтверждение:</b>", "")
    current_html = re.sub(r"^✅\s*Записано:.*(?:\n|$)", "", current_html, flags=re.MULTILINE)
    current_html = re.sub(r"^❌\s*Действие .* отменено\.?\s*(?:\n|$)", "", current_html, flags=re.MULTILINE)

    if preview_text and preview_text in current_html:
        base_text = current_html.replace(preview_text, "").strip()
    else:
        # Fallback: удаляем блок черновика по заголовку, если точное совпадение не найдено
        draft_patterns = [
            r"✏️\s*<b>Редактирование события</b>\n.*?(?=\n\n❓|\Z)",
            r"🗑️\s*<b>Удаление события</b>\n.*?(?=\n\n❓|\Z)",
            r"📅\s*<b>Черновик события</b>\n.*?(?=\n\n❓|\Z)",
            r"📝\s*<b>Черновик задачи</b>\n.*?(?=\n\n❓|\Z)",
            r"✏️\s*<b>Обновление задачи</b>\n.*?(?=\n\n❓|\Z)",
        ]
        cleaned_html = current_html
        for pattern in draft_patterns:
            cleaned_html = re.sub(pattern, "", cleaned_html, flags=re.DOTALL)
        cleaned_html = re.sub(r"\n{3,}", "\n\n", cleaned_html).strip()
        base_text = cleaned_html

    status_line = _build_status_line(tool_name, preview_text, "cancel")
    new_base_text = _append_status(base_text, status_line)

    system_injection = (
        f"SYSTEM_EVENT: User CANCELLED action '{tool_name}'. "
        f"Resume the previous task (e.g. report generation) taking into account that the action was cancelled. "
        "Do NOT re-attempt this cancelled action unless the user explicitly asks."
    )

    if batch_id:
        system_state_repo = container.system_state_repo
        state_key = f"approval_batch:{batch_id}"
        raw_state = await system_state_repo.get_state(state_key, "{}")
        try:
            state = json.loads(raw_state) if raw_state else {}
        except json.JSONDecodeError:
            state = {}

        rejected = state.get("rejected", [])
        rejected.append({
            "id": action_id,
            "tool": tool_name,
            "preview": preview_text,
        })
        state["rejected"] = rejected
        state.setdefault("approved", [])
        await system_state_repo.set_state(state_key, json.dumps(state, ensure_ascii=False))

        queue = await _load_approval_queue(system_state_repo, batch_id)
        next_action = None
        while queue and not next_action:
            next_id = queue.pop(0)
            next_action = await pending_actions_repo.get_action(next_id)

        await _save_approval_queue(system_state_repo, batch_id, queue)

        if next_action:
            next_text = (
                f"{new_base_text}\n\n{next_action.preview_text}"
                "\n\n❓ <b>Требуется подтверждение:</b>"
            )
            await callback.message.edit_text(next_text, parse_mode="HTML")
            await callback.message.edit_reply_markup(
                reply_markup=get_confirmation_keyboard(next_action.id)
            )
            return

        system_injection = (
            "SYSTEM_EVENT: Approval batch completed. "
            f"Approved: {state.get('approved', [])}. Rejected: {state.get('rejected', [])}. "
            "Continue the original task and reference this summary. "
            "Do NOT output an extra confirmation line like '✅ ... подтверждена'. "
            "Do NOT re-attempt to schedule or modify any rejected items unless the user explicitly asks."
        )
        await system_state_repo.set_state(state_key, "")
        await continue_in_same_message(callback.message, new_base_text, system_injection)
    else:
        await continue_in_same_message(callback.message, new_base_text, system_injection)
