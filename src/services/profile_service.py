from __future__ import annotations

import re
from typing import Dict, Any


def extract_profile_updates_from_text(text: str) -> Dict[str, Any]:
    if not text:
        return {}

    updates: Dict[str, Any] = {}

    height_match = re.search(r"(?:рост|height)[\s:-]*(\d{2,3})", text, re.IGNORECASE)
    if height_match:
        updates["height"] = int(height_match.group(1))

    weight_match = re.search(r"(?:вес|weight)[\s:-]*(\d{2,3}(?:[.,]\d)?)", text, re.IGNORECASE)
    if weight_match:
        updates["weight"] = float(weight_match.group(1).replace(",", "."))

    return updates
