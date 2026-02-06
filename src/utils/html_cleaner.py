import re
from bs4 import BeautifulSoup

from src.infrastructure.telemetry import logger

# Разрешенные HTML-теги для Telegram
ALLOWED_TAGS = {"b", "i", "u", "s", "code", "pre", "a", "tg-spoiler"}


def sanitize_html(text: str) -> str:
    """
    Конвертирует Markdown в HTML и валидирует теги для Telegram.
    Использует BeautifulSoup для надежного парсинга HTML.
    """
    if not text:
        return ""

    # 0. Удаляем thinking/thought строки (артефакты некоторых моделей)
    text = re.sub(r"^thought:\s*", "", text, flags=re.IGNORECASE | re.MULTILINE)
    text = re.sub(r"^thinking:\s*", "", text, flags=re.IGNORECASE | re.MULTILINE)

    # 1. Очистка галлюцинаций (названия инструментов, лишние ID)
    text = re.sub(r"resolve_overlaps", "", text, flags=re.IGNORECASE)
    text = re.sub(r"shift_day_schedule", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[\[\(]ID:.*?[\]\)]", "", text, flags=re.IGNORECASE)

    # 2. Markdown -> HTML конвертация
    text = re.sub(r"^\s*[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)  # Убираем hr
    text = re.sub(r"^\s*#{1,6}\s+(.*?)\s*$", r"\n<b>\1</b>", text, flags=re.MULTILINE)  # Заголовки
    text = re.sub(r"^\s*[\-\*]\s+", "• ", text, flags=re.MULTILINE)  # Списки
    text = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", text)  # Bold
    text = re.sub(r"(?<!\*)\*(.*?)\*(?!\*)", r"<i>\1</i>", text)  # Italic
    text = re.sub(r"\n{3,}", "\n\n", text)  # Убираем лишние переносы

    # 3. Валидация HTML через BeautifulSoup
    text = fix_html_tags(text)

    return text.strip()


def fix_html_tags(text: str) -> str:
    """
    Удаляет невалидные теги и исправляет вложенность с помощью BeautifulSoup.
    Оставляет только разрешенные в Telegram теги.
    """
    try:
        soup = BeautifulSoup(text, "html.parser")

        # Удаляем специальные thinking-теги полностью вместе с содержимым
        for thinking_tag in soup.find_all(["think", "thinking"]):
            thinking_tag.decompose()

        # Рекурсивно обрабатываем все теги
        for tag in soup.find_all(True):  # True = все теги
            if tag.name not in ALLOWED_TAGS:
                # Заменяем неразрешенный тег его содержимым (unwrap)
                tag.unwrap()
            else:
                # Для разрешенных тегов: удаляем все атрибуты кроме href для <a>
                if tag.name == "a":
                    # Оставляем только href
                    allowed_attrs = {"href": tag.get("href")} if tag.get("href") else {}
                    tag.attrs = allowed_attrs
                else:
                    # Удаляем все атрибуты
                    tag.attrs = {}

        # Преобразуем обратно в строку
        # decode_contents() возвращает содержимое без внешнего тега
        result = soup.decode_contents()

        return result

    except Exception as e:
        # Если парсинг не удался, возвращаем текст без HTML
        logger.warning(f"HTML parsing failed: {e}")
        return strip_html(text)


def strip_html(text: str) -> str:
    """Удаляет все HTML-теги для fallback plain text отправки."""
    if not text:
        return ""
    try:
        soup = BeautifulSoup(text, "html.parser")
        return soup.get_text()
    except Exception as e:
        logger.warning(f"HTML stripping failed: {e}")
        return ""
