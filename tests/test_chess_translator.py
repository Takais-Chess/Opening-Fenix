import json
import os
import pytest

from opening_fenix.core.services.chess_translator import (
    apply_post_rules,
    apply_pre_rewrites,
    cleanup_grammar_and_punctuation,
    convert_san_move,
    load_chess_glossary,
    mask_chess_notation,
    translate_chess_verbal_text,
    unmask_chess_notation,
)
from opening_fenix.core.utils import translate_chess_comment


def test_glossary_loads_cleanly():
    glossary = load_chess_glossary()
    assert "en->de" in glossary
    assert "de->en" in glossary
    assert len(glossary["en->de"]["post_rules"]) >= 50
    assert len(glossary["de->en"]["post_rules"]) >= 20


def test_move_masking_and_san_conversion_en_to_de():
    text = "After 12...Qc7 13.Rfe1!? we play Nf3 and Bxb5+, or O-O-O and e8=Q."
    masked, tokens = mask_chess_notation(text)
    assert "Qc7" not in masked
    assert "Nf3" not in masked
    assert "O-O-O" not in masked
    assert "[[M0]]" in masked

    restored, ok = unmask_chess_notation(masked, tokens, tgt_lang="de", convert_san=True)
    assert ok is True
    assert "12...Dc7" in restored
    assert "13.Tfe1!?" in restored
    assert "Sf3" in restored
    assert "Lxb5+" in restored
    assert "O-O-O" in restored
    assert "e8=D" in restored


def test_move_masking_and_san_conversion_de_to_en():
    text = "Nach 4...Sc6 5.Lg5 Dd2 und Tfe1 folgt b4-b5."
    masked, tokens = mask_chess_notation(text)
    restored, ok = unmask_chess_notation(masked, tokens, tgt_lang="en", convert_san=True)
    assert ok is True
    assert "4...Nc6" in restored
    assert "5.Bg5" in restored
    assert "Qd2" in restored
    assert "Rfe1" in restored
    assert "b4-b5" in restored


def test_lowercase_b_file_not_converted_as_bishop():
    assert convert_san_move("b4", "de") == "b4"
    assert convert_san_move("bxc3", "de") == "bxc3"
    assert convert_san_move("Bb4", "de") == "Lb4"
    assert convert_san_move("1...d5", "en") == "1...d5"
    assert convert_san_move("1...Dd5", "en") == "1...Qd5"


def test_en_to_de_chess_lingo_post_rules():
    raw_mt = (
        "Entwicklungsvorsprung und eine volle Entschädigung für den geopferten Bauern. "
        "Der Ritter und der Bischof kontrollieren die offenen Reihen, während die Königin "
        "auf der B-Datei steht und das e4-Quadrat mit einem Scheck angreift."
    )
    fixed = apply_post_rules(raw_mt, "en", "de")
    fixed = cleanup_grammar_and_punctuation(fixed, "de")

    assert "Kompensation" in fixed
    assert "Entschädigung" not in fixed
    assert "Springer" in fixed
    assert "Läufer" in fixed
    assert "Dame" in fixed
    assert "offenen Linien" in fixed
    assert "b-Linie" in fixed
    assert "e4-Feld" in fixed
    assert "mit Schach" in fixed


def test_de_to_en_chess_lingo_post_rules():
    raw_mt = (
        "This leads to the main variant by switching trains. "
        "The tower is on the open line, and White wins with a pike after a loss of quality."
    )
    fixed = apply_post_rules(raw_mt, "de", "en")
    fixed = cleanup_grammar_and_punctuation(fixed, "en")

    assert "main line" in fixed
    assert "transposition" in fixed
    assert "The rook" in fixed
    assert "open file" in fixed
    assert "with a skewer" in fixed
    assert "loss of the exchange" in fixed


def test_pre_rewrites_disambiguate_chess_idioms():
    en = "We want to castle queenside and end in perpetual with a check."
    rewritten_en = apply_pre_rewrites(en, "en", "de")
    assert "castle long" in rewritten_en
    assert "end in perpetual check" in rewritten_en
    assert "with check" in rewritten_en

    de = "2...e6 führt per Zugumstellung ins Abgelehnte Damengambit."
    rewritten_de = apply_pre_rewrites(de, "de", "en")
    assert "Transposition" in rewritten_de


def test_grammar_cleanup_german_and_english():
    de = "Druck auf den E-Bauern und die F-Linie , die die Stellung öffnet ."
    de_clean = cleanup_grammar_and_punctuation(de, "de")
    assert "e-Bauern" in de_clean
    assert "f-Linie," in de_clean
    assert "die die" not in de_clean

    en = "White has an rook on the C-file and a outpost on d5 ."
    en_clean = cleanup_grammar_and_punctuation(en, "en")
    assert "a rook" in en_clean
    assert "c-file" in en_clean
    assert "an outpost" in en_clean


def test_pipeline_placeholder_fallback_if_mt_drops_token():
    calls = []

    def flaky_mt(text, src, tgt):
        calls.append(text)
        if "[[M0]]" in text:
            return "Truncated output without placeholder"
        return "Vollständige Entschädigung nach 1.e4"

    res = translate_chess_verbal_text(
        "Full compensation after 1.e4",
        src_lang="en",
        tgt_lang="de",
        translate_fn=flaky_mt,
    )
    assert len(calls) == 2
    assert "Kompensation" in res
    assert "1.e4" in res


def test_translate_chess_comment_preserves_chessbase_tags_and_eval(monkeypatch):
    def fake_translate(verbal_text, src_lang="en", tgt_lang="de", timeout=6.0, convert_san=True):
        return "Volle Kompensation für den Bauern."

    monkeypatch.setattr(
        "opening_fenix.core.services.chess_translator.translate_chess_verbal_text",
        fake_translate,
    )
    raw = "[%cal Ge2e4,Rf1b5] Full compensation for the pawn.\n±"
    out = translate_chess_comment(raw, src_lang="en", tgt_lang="de")
    assert "[%cal Ge2e4,Rf1b5]" in out
    assert "Volle Kompensation für den Bauern." in out
    assert out.endswith("±")


def test_concatenated_file_pawn_and_chess_words():
    en = "Push the cpawn and hpawns, open the cfile, control the d4square, and watch the backrank."
    rewritten = apply_pre_rewrites(en, "en", "de")
    assert "c-pawn" in rewritten
    assert "h-pawns" in rewritten
    assert "c-file" in rewritten
    assert "d4 square" in rewritten
    assert "first rank" in rewritten

    # Square+pawn should split before masking so the square is preserved and translated
    def mock_mt(text, src, tgt):
        return (
            text.replace("c-pawn", "C-Bauer")
            .replace("-pawn", "-Bauer")
        )

    res = translate_chess_verbal_text(
        "Attack the cpawn and the e4pawn.",
        src_lang="en",
        tgt_lang="de",
        translate_fn=mock_mt,
    )
    assert "c-Bauer" in res
    assert "e4-Bauer" in res

    # Post-rule fallback if MT leaves concatenated word untranslated
    post_de = apply_post_rules("Der cpawn auf der cfile.", "en", "de")
    assert "c-Bauer" in post_de
    assert "c-Linie" in post_de

    # DE -> EN concatenated terms
    pre_de = apply_pre_rewrites("Der cBauer auf der dLinie.", "de", "en")
    assert "c-Bauer" in pre_de
    assert "d-Linie" in pre_de
