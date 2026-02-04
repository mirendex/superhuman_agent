import re
import logging
from bs4 import BeautifulSoup
from aiogram import Bot
from aiogram.types import Message

logger = logging.getLogger(__name__)

class TelegramFormatter:
    """
    Очищает текст и конвертирует Markdown-разметку в поддерживаемый Telegram HTML.
    """
    ALLOWED_TAGS = ['b', 'strong', 'i', 'em', 'u', 'ins', 's', 'strike', 'del', 'code', 'pre', 'a']

    def format_message(self, text: str) -> str:
        if not text:
            return ""
        
        # --- ЭТАП 1: Конвертация Markdown в HTML ---
        
        # 1. Жирный текст: **text** -> <b>text</b>
        # (Используем ? для нежадного поиска, чтобы не захватить полтекста)
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        
        # 2. Жирный текст (альтернатива): __text__ -> <b>text</b>
        text = re.sub(r'__(.*?)__', r'<b>\1</b>', text)
        
        # 3. Курсив: *text* (если это не часть списка) -> <i>text</i>
        # Сложный момент, так как * используется и для списков. 
        # Делаем замену только если * окружен буквами/цифрами, а не пробелами/началом строки.
        # Но для надежности лучше оставить курсив LLM на совести промпта, а здесь править только жирный.

        # 4. Заголовки Markdown: ## Title -> <b>Title</b>
        text = re.sub(r'^\s*#{1,6}\s+(.+)$', r'<b>\1</b>', text, flags=re.MULTILINE)
        
        # 5. Списки: * Пункт -> • Пункт (красивые буллиты)
        text = re.sub(r'^\s*[\-\*]\s+', '• ', text, flags=re.MULTILINE)

        # --- ЭТАП 2: Чистка HTML ---
        try:
            soup = BeautifulSoup(text, 'html.parser')
            
            for tag in soup.find_all(True):
                if tag.name not in self.ALLOWED_TAGS:
                    tag.unwrap() # Удаляем запрещенные теги (<p>, <div>), оставляя текст
                else:
                    # Очистка атрибутов (кроме href для ссылок)
                    if tag.name == 'a':
                        href = tag.get('href')
                        tag.attrs = {'href': href} if href else {}
                    else:
                        tag.attrs = {}
            
            # Получаем чистый HTML
            return soup.decode_contents()
            
        except Exception as e:
            logger.warning(f"HTML parsing failed: {e}")
            return self.strip_html(text)

    @staticmethod
    def strip_html(text: str) -> str:
        """Полное удаление тегов (на случай ошибки)."""
        return re.sub(r'<[^>]+>', '', text)

# --- УНИВЕРСАЛЬНЫЕ ФУНКЦИИ ОТПРАВКИ ---

async def safe_send_message(bot: Bot, chat_id: int, text: str, **kwargs):
    formatter = TelegramFormatter()
    try:
        clean_text = formatter.format_message(text)
        return await bot.send_message(chat_id, clean_text, parse_mode="HTML", **kwargs)
    except Exception as e:
        logger.warning(f"⚠️ Ошибка HTML отправки: {e}. Пробую Plain Text.")
        plain_text = formatter.strip_html(text)
        return await bot.send_message(chat_id, plain_text, parse_mode=None, **kwargs)

async def safe_reply(message: Message, text: str, **kwargs):
    formatter = TelegramFormatter()
    try:
        clean_text = formatter.format_message(text)
        return await message.answer(clean_text, parse_mode="HTML", **kwargs)
    except Exception as e:
        logger.warning(f"⚠️ Ошибка HTML ответа: {e}. Пробую Plain Text.")
        plain_text = formatter.strip_html(text)
        return await message.answer(plain_text, parse_mode=None, **kwargs)