import re
from bs4 import BeautifulSoup

from src.infrastructure.telemetry import logger

# Allowed HTML tags for Telegram
ALLOWED_TAGS = {"b", "i", "u", "s", "code", "pre", "a", "tg-spoiler"}


def sanitize_html(text: str) -> str:
    """
    Convert Markdown to HTML and validate tags for Telegram.
    Uses BeautifulSoup for robust HTML parsing.
    """
    if not text:
        return ""

    # 0. Remove thinking/thought lines (artifacts from some models)
    text = re.sub(r"^thought:\s*", "", text, flags=re.IGNORECASE | re.MULTILINE)
    text = re.sub(r"^thinking:\s*", "", text, flags=re.IGNORECASE | re.MULTILINE)

    # 1. Cleanup hallucinations (tool names, extra IDs)
    text = re.sub(r"resolve_overlaps", "", text, flags=re.IGNORECASE)
    text = re.sub(r"shift_day_schedule", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[\[\(]ID:.*?[\]\)]", "", text, flags=re.IGNORECASE)

    # 2. Markdown -> HTML conversion
    text = re.sub(r"^\s*[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)  # Remove hr
    text = re.sub(r"^\s*#{1,6}\s+(.*?)\s*$", r"\n<b>\1</b>", text, flags=re.MULTILINE)  # Headers
    text = re.sub(r"^\s*[\-\*]\s+", "• ", text, flags=re.MULTILINE)  # Lists
    text = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", text)  # Bold
    text = re.sub(r"(?<!\*)\*(.*?)\*(?!\*)", r"<i>\1</i>", text)  # Italic
    text = re.sub(r"\n{3,}", "\n\n", text)  # Remove extra line breaks

    # 3. Validate HTML via BeautifulSoup
    text = fix_html_tags(text)

    return text.strip()


def fix_html_tags(text: str) -> str:
    """
    Remove invalid tags and fix nesting via BeautifulSoup.
    Keep only Telegram-allowed tags.
    """
    try:
        soup = BeautifulSoup(text, "html.parser")

        # Remove special thinking tags with their content
        for thinking_tag in soup.find_all(["think", "thinking"]):
            thinking_tag.decompose()

        # Recursively process all tags
        for tag in soup.find_all(True):  # True = all tags
            if tag.name not in ALLOWED_TAGS:
                # Replace disallowed tag with its content (unwrap)
                tag.unwrap()
            else:
                # For allowed tags: remove all attrs except href for <a>
                if tag.name == "a":
                    # Keep only href
                    allowed_attrs = {"href": tag.get("href")} if tag.get("href") else {}
                    tag.attrs = allowed_attrs
                else:
                    # Remove all attributes
                    tag.attrs = {}

        # Convert back to string
        # decode_contents() returns content without wrapper tag
        result = soup.decode_contents()

        return result

    except Exception as e:
        # If parsing fails, return plain text
        logger.warning(f"HTML parsing failed: {e}")
        return strip_html(text)


def strip_html(text: str) -> str:
    """Remove all HTML tags for plain-text fallback sending."""
    if not text:
        return ""
    try:
        soup = BeautifulSoup(text, "html.parser")
        return soup.get_text()
    except Exception as e:
        logger.warning(f"HTML stripping failed: {e}")
        return ""
