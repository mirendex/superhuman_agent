from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from src.infrastructure.container import get_container

router = Router()

@router.message(CommandStart())
async def cmd_start(message: Message):
    auth_service = get_container().auth_service
    auth_status = "🟢 Подключен" if not auth_service.needs_authorization() else "🔴 Требуется /auth"
    await message.answer(
        "🚀 <b>LifeOS v3.3</b>\n\n"
        f"<b>Google:</b> {auth_status}\n\n"
        "<b>Команды:</b>\n"
        "/auth — авторизация Google\n"
        "/authstatus — статус подключения\n"
        "/reset — сброс контекста\n"
        "/full_reset — полный сброс (без удаления стратегий)\n\n"
        "Просто напиши мне что нужно сделать!"
    )

@router.message(Command("reset"))
async def cmd_reset(message: Message):
    container = get_container()
    agent = container.core_agent
    response = await agent.run("/reset")
    await message.answer(response)

@router.message(Command("full_reset"))
async def cmd_full_reset(message: Message):
    container = get_container()
    agent = container.core_agent
    response = await agent.run("/full_reset")
    await message.answer(response)

@router.message(Command("auth"))
async def cmd_auth(message: Message):
    auth_service = get_container().auth_service
    if not auth_service.needs_authorization():
        await message.answer("✅ Google авторизация уже активна! Всё работает.")
        return
    auth_url = auth_service.generate_auth_url()
    if not auth_url:
        await message.answer("❌ Не удалось сгенерировать ссылку. Проверь credentials.json.")
        return
    await message.answer(
        "🔐 <b>Авторизация Google</b>\n\n"
        "1️⃣ Перейди по ссылке ниже\n"
        "2️⃣ Войди в свой Google аккаунт\n"
        "3️⃣ Разреши доступ приложению\n"
        "4️⃣ Скопируй полученный код\n"
        "5️⃣ Отправь код мне командой:\n"
        "<code>/authcode КОД</code>\n\n"
        f"🔗 <a href=\"{auth_url}\">Открыть страницу авторизации</a>",
        disable_web_page_preview=True
    )

@router.message(Command("authcode"))
async def cmd_authcode(message: Message):
    auth_service = get_container().auth_service
    if not auth_service.has_pending_auth():
        await message.answer("⚠️ Нет активного запроса. Сначала выполни /auth")
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("❌ Код не указан.")
        return
    auth_code = parts[1].strip()
    status_msg = await message.answer("⏳ Проверяю код...")
    success = auth_service.exchange_auth_code(auth_code)
    if success:
        await status_msg.edit_text(
            "✅ <b>Авторизация успешна!</b>\n\n"
            "Теперь у меня есть доступ к:\n"
            "• 📅 Google Calendar\n"
            "• 💪 Google Fit\n"
            "• ✅ Google Tasks\n\n"
            "Можешь использовать все функции бота!"
        )
    else:
        await status_msg.edit_text(
            "❌ <b>Неверный или устаревший код.</b>\n\n"
            "Попробуй снова:\n"
            "1. Выполни /auth\n"
            "2. Перейди по новой ссылке\n"
            "3. Отправь свежий код"
        )

@router.message(Command("authstatus"))
async def cmd_authstatus(message: Message):
    auth_service = get_container().auth_service
    if auth_service.needs_authorization():
        pending = " (ожидается код)" if auth_service.has_pending_auth() else ""
        await message.answer(f"🔴 <b>Не авторизован</b>{pending}")
    else:
        await message.answer("🟢 <b>Авторизация активна</b>")