import json
import re
import asyncio
from loguru import logger
from aiogram import Router, F
from aiogram.types import CallbackQuery

from src.infrastructure.container import get_container
from src.utils.ux import ProgressReporter, continue_in_same_message
from src.keyboards import get_planning_keyboard
from src.tools.health_tools import log_nutrition_tool

router = Router()

@router.callback_query(F.data.startswith("plan_"))
async def handle_planning_callbacks(callback: CallbackQuery):
    container = get_container()
    agent = container.core_agent
    memory = container.memory
    bot = container.bot
    
    action = callback.data.split("_")[1]  # 'approve' или 'cancel'
    
    # 1. Убираем клавиатуру у старого сообщения
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    if action == "cancel":
        await callback.answer("Отменяю...")
        # Отправляем команду сброса агенту
        response = await agent.run("/reset_planning")
        await callback.message.answer(response)

    elif action == "approve":
        await callback.answer("Принято! Генерирую следующий этап...", show_alert=False)
        
        # Используем ProgressReporter
        progress = ProgressReporter(callback.message.chat.id, bot)
        await progress.init_message("Анализирую утвержденный план...", "🤔")
        
        try:
            # 2. Отправляем агенту специальную фразу-триггер
            response = await agent.run("APPROVE_CURRENT_STAGE", progress_callback=progress.send_status)
            
            # 3. Проверяем, нужна ли клавиатура для следующего этапа
            current_phase = await memory.get_planning_phase()
            
            # Кнопки показываем, если планирование продолжается (не IDLE)
            keyboard = None
            if current_phase != "IDLE":
                keyboard = get_planning_keyboard(show_approve=True)
            
            # 4. Выводим ответ
            await progress.finish_with_response(response, reply_markup=keyboard)
            
            # Фоновое сжатие истории
            asyncio.create_task(agent.schedule_background_compression())
            
        except Exception as e:
            logger.error(f"Planning callback error: {e}")
            await progress.cleanup()
            await callback.message.answer(f"⚠️ Ошибка: {e}")

@router.callback_query(F.data.startswith("nutri_"))
async def handle_nutrition_callbacks(callback: CallbackQuery):
    container = get_container()
    memory = container.memory
    
    action = callback.data.split("_")[1]
    user_id = callback.from_user.id
    
    if action == "cancel":
        await memory.delete_pending_nutrition(user_id)
        await callback.message.edit_text("❌ Запись отменена.", reply_markup=None)
        await callback.answer("Отменено")
        
    elif action == "confirm":
        data = await memory.pop_pending_nutrition(user_id)
        if not data:
            await callback.answer("⚠️ Данные устарели", show_alert=True)
            await callback.message.edit_reply_markup(reply_markup=None)
            return

        await callback.answer("Записываю...")
        await log_nutrition_tool(data)
        
        original_text = callback.message.html_text or callback.message.text
        original_text = original_text.replace("📝 <b>Записать в журнал?</b>", "")
        final_text = f"{original_text}\n\n✅ <b>Записано в Google Fit</b>"
        
        try:
            await callback.message.edit_text(final_text, parse_mode="HTML", reply_markup=None)
        except:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer(f"✅ Записано: {data['food_item_name']}")

@router.callback_query(F.data.startswith("confirm_act_"))
async def handle_action_confirm(callback: CallbackQuery):
    container = get_container()
    memory = container.memory
    agent = container.core_agent
    
    action_id = int(callback.data.split("_")[2])
    
    # 1. Получаем действие из БД
    action = await memory.get_pending_action(action_id)
    if not action:
        await callback.answer("⚠️ Действие устарело", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return

    # Убираем кнопки
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Принято, выполняю...", show_alert=False)
    
    try:
        # 2. Выполняем инструмент
        args = json.loads(action.tool_args_json)
        result_obj = await agent.tool_executor.execute(
            action.tool_name, 
            args, 
            bypass_safety=True
        )
        
        # 3. Удаляем черновик из БД
        await memory.delete_pending_action(action_id)
        
        # 4. ФОРМИРОВАНИЕ ОТВЕТА
        tool_output = result_obj.result
        
        if len(tool_output) > 200 and "\n" in tool_output:
             summary_line = tool_output.split("\n")[0]
             tool_output = f"{summary_line}..."

        # 🔥 FIX: РАДИКАЛЬНОЕ УПРОЩЕНИЕ - просто показываем результат
        new_base_text = tool_output

        system_injection = (
            f"SYSTEM_EVENT: User CONFIRMED action '{action.tool_name}'. "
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

@router.callback_query(F.data.startswith("cancel_act_"))
async def handle_action_cancel(callback: CallbackQuery):
    container = get_container()
    memory = container.memory
    
    action_id = int(callback.data.split("_")[2])
    
    action = await memory.get_pending_action(action_id)
    tool_name = action.tool_name if action else "unknown"
    preview_text = action.preview_text if action else ""
    
    await memory.delete_pending_action(action_id)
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
        new_base_text = f"{current_html}\n\n{cancel_message}"
        
    system_injection = (
        f"SYSTEM_EVENT: User CANCELLED action '{tool_name}'. "
        f"Resume the previous task (e.g. report generation) taking into account that the action was cancelled."
    )
    
    await continue_in_same_message(callback.message, new_base_text, system_injection)