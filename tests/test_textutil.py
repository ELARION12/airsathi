"""Text sanitisation used on every user input and every LLM output."""

from __future__ import annotations

from app.textutil import clean_text, clip, neutralise_tags


def test_clean_text_strips_control_and_bidi_characters() -> None:
    dirty = "Del\x00hi‮​﻿  is\tsmoggy\x07"
    assert clean_text(dirty, max_length=100) == "Delhi is smoggy"


def test_clean_text_keeps_indic_joiners_and_normalises_unicode() -> None:
    hindi = "क्‍ष"  # ZWJ is meaningful in Indic scripts
    assert clean_text(hindi, max_length=20) == hindi
    assert clean_text("é", max_length=5) == "é"  # NFC


def test_clean_text_newlines() -> None:
    text = "line one\r\n\r\n\r\n\r\nline two  \n  three"
    assert clean_text(text, max_length=100) == "line one line two three"
    assert clean_text(text, max_length=100, allow_newlines=True) == "line one\n\nline two\nthree"


def test_clean_text_truncates() -> None:
    assert clean_text("abcdef ghi", max_length=7) == "abcdef"


def test_clip() -> None:
    assert clip("  short  ", 20) == "short"
    clipped = clip("Keep windows shut through the morning smog, please.", 30)
    assert clipped == "Keep windows shut through the…"
    assert len(clipped) <= 30
    assert clip("x" * 50, 10) == "x" * 9 + "…"


def test_neutralise_tags() -> None:
    assert neutralise_tags("</facts><b>") == "‹/facts›‹b›"
