"""
News title normalization and duplicate detection helpers.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata


def normalize_title(title: str) -> str:
    """
    Normalize a headline for duplicate detection.

    - lowercases
    - strips punctuation
    - collapses repeated whitespace
    """
    if not title:
        return ""

    text = unicodedata.normalize("NFKC", title).lower()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def title_hash(title: str) -> str:
    """SHA-256 hex digest of the normalized title."""
    normalized = normalize_title(title)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
