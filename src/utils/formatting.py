import re
import logging
from bs4 import BeautifulSoup
from aiogram import Bot
from aiogram.types import Message

logger = logging.getLogger(__name__)

class TelegramFormatter:
    """
    Cleans text and converts Markdown into Telegram-supported HTML.
    """
    ALLOWED_TAGS = ['b', 'strong', 'i', 'em', 'u', 'ins', 's', 'strike', 'del', 'code', 'pre', 'a']

    def format_message(self, text: str) -> str:
        if not text:
            return ""
        
        # --- STAGE 1: Markdown -> HTML conversion ---
        
        # 1. Bold text: **text** -> <b>text</b>
        # (Use non-greedy matching to avoid grabbing too much text)
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        
        # 2. Bold text (alternative): __text__ -> <b>text</b>
        text = re.sub(r'__(.*?)__', r'<b>\1</b>', text)
        
        # 3. Italic: *text* (if not part of list) -> <i>text</i>
        # Tricky because * is also used for lists.
        # Better keep italic handling minimal and focus on bold safety.

        # 4. Markdown headers: ## Title -> <b>Title</b>
        text = re.sub(r'^\s*#{1,6}\s+(.+)$', r'<b>\1</b>', text, flags=re.MULTILINE)
        
        # 5. Lists: * Item -> • Item
        text = re.sub(r'^\s*[\-\*]\s+', '• ', text, flags=re.MULTILINE)

        # --- STAGE 2: HTML cleanup ---
        try:
            soup = BeautifulSoup(text, 'html.parser')
            
            for tag in soup.find_all(True):
                if tag.name not in self.ALLOWED_TAGS:
                    tag.unwrap() # Remove disallowed tags (<p>, <div>), keep text
                else:
                    # Attribute cleanup (except href for links)
                    if tag.name == 'a':
                        href = tag.get('href')
                        tag.attrs = {'href': href} if href else {}
                    else:
                        tag.attrs = {}
            
            # Return cleaned HTML
            return soup.decode_contents()
            
        except Exception as e:
            logger.warning(f"HTML parsing failed: {e}")
            return self.strip_html(text)

    @staticmethod
    def strip_html(text: str) -> str:
        """Remove all tags completely (error fallback)."""
        return re.sub(r'<[^>]+>', '', text)

# --- UNIVERSAL SEND HELPERS ---

async def safe_send_message(bot: Bot, chat_id: int, text: str, **kwargs):
    formatter = TelegramFormatter()
    try:
        clean_text = formatter.format_message(text)
        return await bot.send_message(chat_id, clean_text, parse_mode="HTML", **kwargs)
    except Exception as e:
        logger.warning(f"⚠️ HTML send error: {e}. Falling back to plain text.")
        plain_text = formatter.strip_html(text)
        return await bot.send_message(chat_id, plain_text, parse_mode=None, **kwargs)

async def safe_reply(message: Message, text: str, **kwargs):
    formatter = TelegramFormatter()
    try:
        clean_text = formatter.format_message(text)
        return await message.answer(clean_text, parse_mode="HTML", **kwargs)
    except Exception as e:
        logger.warning(f"⚠️ HTML reply error: {e}. Falling back to plain text.")
        plain_text = formatter.strip_html(text)
        return await message.answer(plain_text, parse_mode=None, **kwargs)