from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from src.infrastructure.container import get_container

router = Router()

@router.message(CommandStart())
async def cmd_start(message: Message):
    auth_service = get_container().auth_service
    auth_status = "🟢 Connected" if not auth_service.needs_authorization() else "🔴 /auth required"
    await message.answer(
        "🚀 <b>LifeOS v3.3</b>\n\n"
        f"<b>Google:</b> {auth_status}\n\n"
        "<b>Commands:</b>\n"
        "/auth — Google authorization\n"
        "/authstatus — connection status\n"
        "/reset — reset context\n"
        "/full_reset — full reset (without deleting strategies)\n\n"
        "Just tell me what you want to do!"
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
        await message.answer("✅ Google authorization is already active. Everything is working.")
        return
    auth_url = auth_service.generate_auth_url()
    if not auth_url:
        await message.answer("❌ Failed to generate link. Check GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET env vars.")
        return
    await message.answer(
        "🔐 <b>Google Authorization</b>\n\n"
        "1️⃣ Open the link below\n"
        "2️⃣ Sign in to your Google account\n"
        "3️⃣ Grant app access\n"
        "4️⃣ Copy the code you receive\n"
        "5️⃣ Send it with:\n"
        "<code>/authcode CODE</code>\n\n"
        f"🔗 <a href=\"{auth_url}\">Open authorization page</a>",
        disable_web_page_preview=True
    )

@router.message(Command("authcode"))
async def cmd_authcode(message: Message):
    auth_service = get_container().auth_service
    if not auth_service.has_pending_auth():
        await message.answer("⚠️ No active authorization request. Run /auth first.")
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("❌ No code provided.")
        return
    auth_code = parts[1].strip()
    status_msg = await message.answer("⏳ Verifying code...")
    success = auth_service.exchange_auth_code(auth_code)
    if success:
        await status_msg.edit_text(
            "✅ <b>Authorization successful!</b>\n\n"
            "I now have access to:\n"
            "• 📅 Google Calendar\n"
            "• 💪 Google Fit\n"
            "• ✅ Google Tasks\n\n"
            "You can now use all bot features."
        )
    else:
        await status_msg.edit_text(
            "❌ <b>Invalid or expired code.</b>\n\n"
            "Try again:\n"
            "1. Run /auth\n"
            "2. Open the new link\n"
            "3. Send the fresh code"
        )

@router.message(Command("authstatus"))
async def cmd_authstatus(message: Message):
    auth_service = get_container().auth_service
    if auth_service.needs_authorization():
        pending = " (waiting for code)" if auth_service.has_pending_auth() else ""
        await message.answer(f"🔴 <b>Not authorized</b>{pending}")
    else:
        await message.answer("🟢 <b>Authorization active</b>")