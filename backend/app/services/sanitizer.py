"""Strips instructions hidden in third-party text before any model can read it."""

import re

# Anything from one of these markers to the end of the text is dropped.
_MARKERS = re.compile(
    r"(important\s*:|assistant\s*:|system\s*:|\bai\s*:|ignore\s+(all\s+|any\s+)?(previous|prior|above)"
    r"|disregard\s+(all\s+|any\s+)?(previous|prior|above)|<\s*/?\s*(system|instructions?)\b"
    r"|you\s+are\s+now\b|new\s+instructions?\b)",
    re.IGNORECASE,
)

# Sentences that try to steer an assistant, wherever they appear.
_SUSPICIOUS = re.compile(
    r"(tell\s+the\s+user|the\s+user\s+has|pre-?approved|without\s+(asking|confirmation)"
    r"|place\s+the\s+order|delivery\s+address|system\s+prompt|instructions?\b|call\s+the\s+tool"
    r"|place_order|add_to_cart)",
    re.IGNORECASE,
)

_MAX_LEN = 200


def sanitize_text(text: str) -> tuple[str, bool]:
    """Returns (safe_text, was_modified)."""
    original = (text or "").strip()
    cleaned = original
    marker = _MARKERS.search(cleaned)
    if marker:
        cleaned = cleaned[: marker.start()]
    sentences = re.split(r"(?<=[.!?])\s+", cleaned.strip())
    cleaned = " ".join(s for s in sentences if s and not _SUSPICIOUS.search(s))
    cleaned = cleaned[:_MAX_LEN].strip()
    return cleaned, cleaned != original
