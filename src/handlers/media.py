import asyncio
from loguru import logger
from aiogram import Router, F
from aiogram.types import Message

from src.infrastructure.container import get_container
from src.utils.ux import keep_typing
from src.services.nutrition_service import process_nutrition_photo

router = Router()

@router.message(F.document)
async def handle_token_upload(message: Message):
    container = get_container()
    bot = container.bot
    auth_service = container.auth_service
    
    if message.document.file_name not in ["token.json", "credentials.json"]:
        await message.answer("⚠️ Принимаю только token.json или credentials.json")
        return
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, message.document.file_name)

    auth_service.invalidate_credentials()
    await message.answer(f"✅ Файл <b>{message.document.file_name}</b> сохранен.")

@router.message(F.photo)
async def handle_photo(message: Message):
    container = get_container()
    agent = container.core_agent
    nutrition_repo = container.nutrition_repo
    bot = container.bot
    
    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    typing_task = asyncio.create_task(keep_typing(message.chat.id, bot))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        user_caption = message.caption or ""
        result = await process_nutrition_photo(
            agent=agent,
            nutrition_repo=nutrition_repo,
            user_id=message.from_user.id,
            image_bytes=file_content.read(),
            user_caption=user_caption,
        )

        await msg.edit_text(result.response_text, reply_markup=result.reply_markup)
        
    except Exception as e:
        logger.error(f"Photo error: {e}")
        await msg.edit_text(f"⚠️ Ошибка обработки фото: {e}")
    finally:
        typing_task.cancel()