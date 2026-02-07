import pytest
from unittest.mock import AsyncMock, MagicMock

from src.utils.formatting import TelegramFormatter, safe_send_message, safe_reply


def test_telegram_formatter_converts_markdown_and_strips_tags():
    formatter = TelegramFormatter()
    text = """
## Title
* item
**bold** <div>bad</div>
"""
    result = formatter.format_message(text)

    assert "<b>Title</b>" in result
    assert "• item" in result
    assert "<b>bold</b>" in result
    assert "<div>" not in result
    assert "bad" in result


@pytest.mark.asyncio
async def test_safe_send_message_html_success():
    bot = MagicMock()
    bot.send_message = AsyncMock(return_value="sent")

    result = await safe_send_message(bot, 1, "**ok**")

    assert result == "sent"
    bot.send_message.assert_called_once()
    args, kwargs = bot.send_message.call_args
    assert kwargs["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_safe_send_message_html_failure_fallback():
    bot = MagicMock()
    bot.send_message = AsyncMock(side_effect=[Exception("boom"), "sent"])

    result = await safe_send_message(bot, 1, "<b>ok</b>")

    assert result == "sent"
    assert bot.send_message.call_count == 2
    args, kwargs = bot.send_message.call_args
    assert kwargs["parse_mode"] is None


@pytest.mark.asyncio
async def test_safe_reply_html_success():
    message = MagicMock()
    message.answer = AsyncMock(return_value="replied")

    result = await safe_reply(message, "**ok**")

    assert result == "replied"
    message.answer.assert_called_once()
    args, kwargs = message.answer.call_args
    assert kwargs["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_safe_reply_html_failure_fallback():
    message = MagicMock()
    message.answer = AsyncMock(side_effect=[Exception("boom"), "replied"])

    result = await safe_reply(message, "<b>ok</b>")

    assert result == "replied"
    assert message.answer.call_count == 2
    args, kwargs = message.answer.call_args
    assert kwargs["parse_mode"] is None