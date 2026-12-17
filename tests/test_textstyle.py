"""Captions in more than Latin: wrapping CJK, right-to-left, and fallback fonts."""

import pytest
from PIL import Image, ImageDraw

from picframe3.gfx import textstyle
from picframe3.gfx.textstyle import (
    TextStyle,
    _break_long,
    _clusters,
    _runs,
    _units,
    _wrap,
    is_rtl,
    region_for_locale,
    render_text,
)

needs_font = pytest.mark.skipif(not textstyle.font_available(), reason="no TrueType font installed")


def _probe():
    return ImageDraw.Draw(Image.new("RGBA", (1, 1)))


def test_units_split_cjk_between_characters_and_keep_spaced_words():
    assert _units("ab cd") == [("", "ab"), (" ", "cd")]
    assert _units("日本語") == [("", "日"), ("", "本"), ("", "語")]


def test_closing_punctuation_never_starts_a_line():
    assert _units("世界。これ") == [("", "世"), ("", "界。"), ("", "こ"), ("", "れ")]
    assert _units("(東京)") [-1][1].endswith(")")


@needs_font
def test_cjk_wraps_between_characters_and_loses_nothing():
    font = TextStyle(size=30).font
    text = "これは長い文章のテストです。折り返されるはずです。"
    lines = _wrap(_probe(), text, font, 200)
    assert len(lines) > 1
    assert "".join(lines) == text
    assert all(ln[0] not in "。、）」" for ln in lines)
    assert all(_probe().textlength(ln, font=font) <= 200 + 1 or len(ln) == 1 for ln in lines)


@needs_font
def test_a_word_wider_than_the_screen_is_cut_not_overflowed():
    font = TextStyle(size=30).font
    lines = _wrap(_probe(), "Donaudampfschifffahrtsgesellschaftskapitän", font, 150)
    assert len(lines) > 1
    assert "".join(lines) == "Donaudampfschifffahrtsgesellschaftskapitän"


@needs_font
def test_latin_text_keeps_one_run_in_the_main_font():
    font = TextStyle(size=30).font
    assert _runs("Hello Welt – Zürich", font) == (("Hello Welt – Zürich", font),)


@needs_font
def test_a_line_the_main_font_cannot_draw_uses_a_fallback(monkeypatch):
    font = TextStyle(size=30).font
    if textstyle.has_glyph(font, "日"):
        pytest.skip("main font already has CJK")
    if not any("CJK" in p or "Fallback" in p or "wqy" in p for p in textstyle.fallback_paths()):
        pytest.skip("no CJK fallback font installed")
    runs = _runs("日本語 Berlin", font)
    assert len(runs) == 1 and runs[0][1] is not font


@needs_font
def test_fallback_list_skips_monospace_and_ui_faces():
    assert not any("Mono" in p or "UI-" in p for p in textstyle.fallback_paths())


def test_rtl_detection_uses_the_first_letter_with_a_direction():
    assert is_rtl("שלום")
    assert is_rtl("مرحبا")
    assert is_rtl("123 שלום")
    assert not is_rtl("Hello שלום")
    assert not is_rtl("2026")


@needs_font
def test_hebrew_is_right_aligned_by_default_but_an_explicit_choice_wins():
    style = TextStyle(size=30, shadow=False)
    text = "שלום עולם שלום עולם שלום\nש"

    def last_line_ink(align):
        img = render_text(text, style, 2000, align=align)
        h = img.height // 2
        box = img.crop((0, h, img.width, img.height)).getchannel("A").getbbox()
        return img.width, box

    width, box = last_line_ink(None)
    assert box is not None and box[2] >= width - 4          # flush right
    width, box = last_line_ink("C")
    assert box[0] > 10 and box[2] < width - 10               # centre stays centre


def test_locale_picks_the_noto_cjk_region_for_han_text():
    assert region_for_locale("zh_CN.UTF-8") == "SC"
    assert region_for_locale("zh_TW") == "TC"
    assert region_for_locale("zh-Hant") == "TC"
    assert region_for_locale("zh_HK.UTF-8") == "HK"
    assert region_for_locale("ko_KR") == "KR"
    assert region_for_locale("ja_JP.UTF-8") == "JP"
    assert region_for_locale("de_DE.UTF-8") == "JP"        # no hint: Japanese, as before
    assert region_for_locale("") == "JP"


def test_kana_and_hangul_decide_the_region_whatever_the_locale():
    assert textstyle._text_region("直骨 かな") == "JP"
    assert textstyle._text_region("한국어") == "KR"


def test_marks_stay_with_their_letter_and_thai_leading_vowels_with_their_consonant():
    assert _clusters("เก็บ") == ["เก็", "บ"]
    assert _clusters("วัน") == ["วั", "น"]
    assert _clusters("e\u0301a") == ["e\u0301", "a"]
    assert _clusters("ab") == ["a", "b"]


@needs_font
def test_a_long_thai_line_without_spaces_wraps_and_loses_nothing():
    font = TextStyle(size=30).font
    text = "เก็บความทรงจำที่สวยงามของครอบครัวไว้ตลอดไป"
    pieces = _break_long(_probe(), text, font, 200)
    assert len(pieces) > 1
    assert "".join(pieces) == text
    assert all(p[-1] not in "เแโใไ" for p in pieces)       # never ends on a leading vowel
