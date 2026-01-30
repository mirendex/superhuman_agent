import json
import asyncio
from loguru import logger
from aiogram import Router, F, Bot
from aiogram.types import Message

from src.infrastructure.container import get_container
from src.infrastructure.google_auth import GoogleAuthService
from src.tools.nutrition_tools import NutritionExpert
from src.tools.health_tools import GoogleFitManager
from src.keyboards import get_nutrition_keyboard
from src.utils.ux import keep_typing

router = Router()

@router.message(F.document)
async def handle_token_upload(message: Message):
    container = get_container()
    bot = container.bot
    
    if message.document.file_name not in ["token.json", "credentials.json"]:
        await message.answer("⚠️ Принимаю только token.json или credentials.json")
        return
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, message.document.file_name)
    
    GoogleAuthService.invalidate_credentials()
    await message.answer(f"✅ Файл <b>{message.document.file_name}</b> сохранен.")

@router.message(F.photo)
async def handle_photo(message: Message):
    container = get_container()
    agent = container.core_agent
    memory = container.memory
    bot = container.bot
    
    # Создаем NutritionExpert на лету, используя клиент агента
    nutritionist = NutritionExpert(client=agent.client)
    fit_manager = GoogleFitManager()

    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    typing_task = asyncio.create_task(keep_typing(message.chat.id, bot))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        user_caption = message.caption or ""
        analysis_json = await nutritionist.analyze_food(file_content.read(), user_caption)
        analysis = json.loads(analysis_json)
        
        dish_name = analysis.get('dish_name', 'Неизвестное блюдо')
        calories = analysis.get('calories', 0)
        portion_grams = analysis.get('portion_grams', 0)
        today_summary = await fit_manager.get_today_nutrition_summary()
        
        nutrition_data = {
            "food_item_name": dish_name,
            "calories": calories,
            "protein": analysis.get('protein', 0),
            "fat": analysis.get('fat', 0),
            "carbs": analysis.get('carbs', 0),
            "meal_type": analysis.get('meal_type', 'unknown')
        }
        await memory.save_pending_nutrition(message.from_user.id, nutrition_data)
        
        system_msg = {
            "role": "system",
            "content": (
                "Ты — опытный нутрициолог LifeOS. Твоя задача — дать краткий совет (1-2 предложения) перед приемом пищи."
                "Будь объективен. Если это вредно — скажи мягко, но честно."
            )
        }
        user_msg = {
            "role": "user",
            "content": (
                f"Я хочу съесть: {dish_name} ({calories} ккал, Б{nutrition_data['protein']} Ж{nutrition_data['fat']} У{nutrition_data['carbs']}).\n"
                f"Сегодня уже съедено: {today_summary}.\n\n"
                f"Дай совет: вписывается ли это в рацион? На что обратить внимание?"
            )
        }
        
        # Прямой вызов без инструментов
        llm_response = await agent.client.chat.completions.create(
            model=agent.model,
            messages=[system_msg, user_msg],
            max_tokens=200
        )
        advice = llm_response.choices[0].message.content.strip()
        
        kbju_text = (
            f"⚖️ <b>{portion_grams}</b> г\n"
            f"🔥 <b>{calories}</b> ккал\n"
            f"🥩 Б: {nutrition_data['protein']}г | 🧈 Ж: {nutrition_data['fat']}г | 🍞 У: {nutrition_data['carbs']}г"
        )
        
        response = (
            f"🍽 <b>{dish_name}</b>\n"
            f"{kbju_text}\n\n"
            f"💡 <i>{advice}</i>\n\n"
            f"📝 <b>Записать в журнал?</b>"
        )
        
        await msg.edit_text(response, reply_markup=get_nutrition_keyboard())
        
    except Exception as e:
        logger.error(f"Photo error: {e}")
        await msg.edit_text(f"⚠️ Ошибка обработки фото: {e}")
    finally:
        typing_task.cancel()