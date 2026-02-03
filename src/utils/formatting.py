import re
import logging
from bs4 import BeautifulSoup
from aiogram import Bot
from aiogram.types import Message

logger = logging.getLogger(__name__)


class TelegramFormatter:
    """
    Очищает текст от неподдерживаемых Telegram HTML-тегов,
    сохраняя структуру (заголовки, списки) насколько это возможно.
    """

    ALLOWED_TAGS = ['b', 'strong', 'i', 'em', 'u', 'ins', 's', 'strike', 'del', 'code', 'pre', 'a']

    def format_message(self, text: str) -> str:
        if not text:
            return ""

        # 1. Сначала простая очистка Markdown-заголовков, которые LLM любит ставить
        # ## Заголовок -> <b>Заголовок</b>
        text = re.sub(r'^\s*#{1,6}\s+(.+)$', r'<b>\1</b>', text, flags=re.MULTILINE)

        # 2. Обработка HTML через BeautifulSoup
        try:
            soup = BeautifulSoup(text, 'html.parser')

            for tag in soup.find_all(True):
                if tag.name not in self.ALLOWED_TAGS:
                    # <header>Title</header> -> Title (убираем тег, оставляем текст)
                    tag.unwrap()
                else:
                    # Очистка атрибутов (кроме href для ссылок)
                    if tag.name == 'a':
                        href = tag.get('href')
                        tag.attrs = {'href': href} if href else {}
                    else:
                        tag.attrs = {}

            return soup.decode_contents()

        except Exception as e:
            logger.warning(f"HTML parsing failed: {e}")
            return self.strip_html(text)

    @staticmethod
    def strip_html(text: str) -> str:
        """Полное удаление тегов для fallback-режима."""
        return re.sub(r'<[^>]+>', '', text)


# --- УНИВЕРСАЛЬНЫЕ ФУНКЦИИ ОТПРАВКИ (Использовать их везде!) ---

async def safe_send_message(bot: Bot, chat_id: int, text: str, **kwargs):
    """
    Безопасная отправка сообщения.
    Сначала пробует HTML, если ошибка — отправляет чистый текст.
    """
    formatter = TelegramFormatter()
    try:
        # Попытка 1: Красивый HTML
        clean_text = formatter.format_message(text)
        return await bot.send_message(chat_id, clean_text, parse_mode="HTML", **kwargs)
    except Exception as e:
        logger.warning(f"⚠️ Ошибка HTML отправки: {e}. Отправляю Plain Text.")
        # Попытка 2: Чистый текст (гарантированная доставка)
        plain_text = formatter.strip_html(text)
        return await bot.send_message(chat_id, plain_text, parse_mode=None, **kwargs)


async def safe_reply(message: Message, text: str, **kwargs):
    """Безопасный ответ на сообщение (reply)."""
    formatter = TelegramFormatter()
    try:
        clean_text = formatter.format_message(text)
        return await message.answer(clean_text, parse_mode="HTML", **kwargs)
    except Exception as e:
        logger.warning(f"⚠️ Ошибка HTML ответа: {e}. Отправляю Plain Text.")
        plain_text = formatter.strip_html(text)
        return await message.answer(plain_text, parse_mode=None, **kwargs)