import re
from loguru import logger
from aiogram import Router, F
from aiogram.types import CallbackQuery

from src.callback_data import ActionCallback
from src.infrastructure.container import get_container
from src.services.action_service import load_pending_action, execute_action, cancel_pending_action
from src.utils.ux import continue_in_same_message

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

        # 🔥 FIX: РАДИКАЛЬНОЕ УПРОЩЕНИЕ - просто показываем результат
        new_base_text = tool_output

        system_injection = (
            f"SYSTEM_EVENT: User CONFIRMED action '{result.tool_name}'. "
            f"The following result is ALREADY displayed to the user: '{tool_output}'. "
            f"🛑 IMPORTANT: The user already sees the '✅ Success' message. "
            f"DO NOT start your response with '✅', 'Done', 'OK' or similar confirmations. "
            f"DO NOT repeat that the event was updated. "
            f"Start DIRECTLY with the next step, context, or question."
        )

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

    action_id = callback_data.action_id

    cancel_result = await cancel_pending_action(pending_actions_repo, action_id)
    tool_name = cancel_result.tool_name
    preview_text = cancel_result.preview_text
    await callback.answer("Отменено")

    # Получаем текст
    current_html = callback.message.html_text or callback.message.text
    current_html = re.sub(r'\[APPROVAL_REQUIRED:\d+\]', '', current_html)
    current_html = current_html.replace("\n\n❓ <b>Требуется подтверждение:</b>", "")

    # Заменяем черновик на статус отмены
    cancel_message = f"❌ Действие {tool_name} отменено."

    if preview_text and preview_text in current_html:
        new_base_text = current_html.replace(preview_text, cancel_message)
    else:
        # Fallback: удаляем блок черновика по заголовку, если точное совпадение не найдено
        draft_patterns = [
            r"✏️\s*<b>Редактирование события</b>\n.*?(?=\n\n❓|\Z)",
            r"🗑️\s*<b>Удаление события</b>\n.*?(?=\n\n❓|\Z)",
            r"📅\s*<b>Черновик события</b>\n.*?(?=\n\n❓|\Z)",
        ]
        cleaned_html = current_html
        for pattern in draft_patterns:
            cleaned_html = re.sub(pattern, "", cleaned_html, flags=re.DOTALL)
        cleaned_html = re.sub(r"\n{3,}", "\n\n", cleaned_html).strip()
        if cleaned_html:
            new_base_text = f"{cleaned_html}\n\n{cancel_message}"
        else:
            new_base_text = cancel_message

    system_injection = (
        f"SYSTEM_EVENT: User CANCELLED action '{tool_name}'. "
        f"Resume the previous task (e.g. report generation) taking into account that the action was cancelled."
    )

    await continue_in_same_message(callback.message, new_base_text, system_injection)
