"""Dependency-free text sanitisation shared by request validation and LLM output handling."""

from __future__ import annotations

import re
import unicodedata

# Control characters, zero-width spaces, BOM and bidi overrides ("Trojan Source" vectors).
# ZWJ/ZWNJ (U+200C/U+200D) are deliberately kept: Indic scripts need them.
_UNSAFE_CHARS = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_HORIZONTAL_SPACE = re.compile(r"[ \t]+")
_EXCESS_NEWLINES = re.compile(r"\n{3,}")


def clean_text(value: str, *, max_length: int, allow_newlines: bool = False) -> str:
    """Normalise unicode, strip unsafe characters and collapse whitespace."""
    text = unicodedata.normalize("NFC", value).replace("\r\n", "\n").replace("\r", "\n")
    text = _UNSAFE_CHARS.sub("", text)
    if not allow_newlines:
        text = text.replace("\n", " ")
    text = _HORIZONTAL_SPACE.sub(" ", text)
    text = _EXCESS_NEWLINES.sub("\n\n", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return text.strip()[:max_length].rstrip()


def clip(text: str, limit: int) -> str:
    """Shorten ``text`` to at most ``limit`` characters on a word boundary."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    if " " in head and not text[limit - 1].isspace():  # cut fell mid-word: drop the fragment
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,.;:-") + "…"


def neutralise_tags(text: str) -> str:
    """Stop user text from opening or closing the XML-style delimiters used in prompts."""
    return text.replace("<", "‹").replace(">", "›")
