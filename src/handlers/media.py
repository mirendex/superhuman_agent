import asyncio
from loguru import logger
from aiogram import Router, F
from aiogram.types import Message

from src.infrastructure.container import get_container
from src.utils.ux import ProgressReporter, keep_typing
from src.utils.formatting import safe_reply
from src.services.nutrition_service import process_nutrition_photo
from src.services.message_service import process_user_text, resolve_text_response
from src.services.voice_service import MAX_VOICE_SECONDS

router = Router()

@router.message(F.document)
async def handle_token_upload(message: Message):
    container = get_container()
    bot = container.bot
    auth_service = container.auth_service
    
    if message.document.file_name not in ["token.json", "credentials.json"]:
        await message.answer("⚠️ I only accept token.json or credentials.json")
        return
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, message.document.file_name)

    auth_service.invalidate_credentials()
    await message.answer(f"✅ File <b>{message.document.file_name}</b> saved.")

@router.message(F.photo)
async def handle_photo(message: Message):
    container = get_container()
    agent = container.core_agent
    nutrition_repo = container.nutrition_repo
    bot = container.bot
    
    msg = await message.answer("📸 <i>Analyzing your meal...</i>")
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
        await msg.edit_text(f"⚠️ Photo processing error: {e}")
    finally:
        typing_task.cancel()


async def _transcribe_and_respond(
    message: Message,
    audio_bytes: bytes,
    duration: int,
    mime_type: str,
) -> None:
    """Shared logic: transcribe audio, show result, run agent, reply."""
    container = get_container()
    agent = container.core_agent
    system_state_repo = container.system_state_repo
    voice_service = container.voice_service
    bot = container.bot

    status_msg = await message.answer("🎙 <i>Transcribing...</i>")
    typing_task = asyncio.create_task(keep_typing(message.chat.id, bot))

    try:
        transcription = await voice_service.transcribe(
            audio_bytes,
            duration_seconds=duration,
            mime_type=mime_type,
        )

        trim_note = f" <i>(first {MAX_VOICE_SECONDS}s)</i>" if duration > MAX_VOICE_SECONDS else ""
        await status_msg.edit_text(
            f"🎙 <i>You said{trim_note}:</i>\n<blockquote>{transcription}</blockquote>"
        )

        progress = ProgressReporter(message.chat.id, bot)
        await progress.init_message("Processing request...", "🔄")

        result = await process_user_text(
            agent, system_state_repo, transcription, progress_callback=progress.send_status
        )
        response_text, keyboard = await resolve_text_response(
            result,
            pending_actions_repo=container.pending_actions_repo,
            system_state_repo=system_state_repo,
        )

        edited = await progress.finish_with_response(response_text, reply_markup=keyboard)
        if not edited:
            await safe_reply(message, response_text, reply_markup=keyboard)

        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Voice error: {e}")
        await status_msg.edit_text(f"⚠️ Voice processing error: {e}")
    finally:
        typing_task.cancel()


@router.message(F.voice)
async def handle_voice(message: Message):
    bot = get_container().bot
    file = await bot.get_file(message.voice.file_id)
    audio_bytes = (await bot.download_file(file.file_path)).read()
    await _transcribe_and_respond(
        message,
        audio_bytes=audio_bytes,
        duration=message.voice.duration or 0,
        mime_type="audio/ogg",
    )


@router.message(F.audio)
async def handle_audio(message: Message):
    bot = get_container().bot
    file = await bot.get_file(message.audio.file_id)
    audio_bytes = (await bot.download_file(file.file_path)).read()
    await _transcribe_and_respond(
        message,
        audio_bytes=audio_bytes,
        duration=message.audio.duration or 0,
        mime_type=message.audio.mime_type or "audio/mpeg",
    )