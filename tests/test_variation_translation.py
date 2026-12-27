import json
import os
import pytest

from opening_fenix.core.services.variation_translation_service import (
    apply_repertoire_variation_translations,
    is_pure_move_variation,
    preview_repertoire_variation_translations,
    translate_move_variation,
    translate_variation_name,
)


def test_pure_move_variation_detection_and_conversion():
    assert is_pure_move_variation("4.Le7") is True
    assert is_pure_move_variation("2... Dxd5") is True
    assert is_pure_move_variation("6.... d5") is True
    assert is_pure_move_variation("7.a5") is True
    assert is_pure_move_variation("5.Qb6") is True
    assert is_pure_move_variation("Französisch") is False
    assert is_pure_move_variation("Classical Main line") is False

    assert translate_move_variation("4.Le7", "en") == "4.Be7"
    assert translate_move_variation("4.Be7", "de") == "4.Le7"
    assert translate_move_variation("2... Dxd5", "en") == "2... Qxd5"
    assert translate_move_variation("2... Sf6", "en") == "2... Nf6"
    assert translate_move_variation("5.Qb6", "de") == "5.Db6"
    assert translate_move_variation("5.Bd7", "de") == "5.Ld7"
    assert translate_move_variation("6.... d5", "en") == "6... d5"
    assert translate_move_variation("7.a5", "de") == "7.a5"


def test_glossary_exact_and_compound_translations():
    r1 = translate_variation_name("Klassische Hauptvariante", "de", "en", allow_web=False)
    assert r1["translated"] == "Classical Main Line"
    assert r1["source_kind"] == "glossary"

    r2 = translate_variation_name("Abtauschvariante", "de", "en", allow_web=False)
    assert r2["translated"] == "Exchange Variation"
    assert r2["source_kind"] == "glossary"

    r3 = translate_variation_name("Vorstoßvariante", "de", "en", allow_web=False)
    assert r3["translated"] == "Advance Variation"
    assert r3["source_kind"] == "glossary"

    r4 = translate_variation_name("Russisch", "de", "en", allow_web=False)
    assert r4["translated"] == "Petrov's Defense"
    assert r4["source_kind"] == "glossary"

    r5 = translate_variation_name("Phillidor", "de", "en", allow_web=False)
    assert r5["translated"] == "Philidor Defense"
    assert r5["source_kind"] == "glossary"

    r6 = translate_variation_name("Advance Variation", "en", "de", allow_web=False)
    assert r6["translated"] == "Vorstoßvariante"
    assert r6["source_kind"] == "glossary"

    r7 = translate_variation_name("Accelerated Dragon", "en", "de", allow_web=False)
    assert r7["translated"] == "Beschleunigter Drache"
    assert r7["source_kind"] == "glossary"


def test_eco_safety_check_and_mixed_language_guard():
    fen_sicilian = "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq c6"

    # Custom user label MUST NOT be overwritten by unrelated ECO entry
    r_custom = translate_variation_name("My Secret Trap", "en", "de", fen=fen_sicilian, slot=1, allow_web=False)
    assert r_custom["source_kind"] != "eco"
    assert r_custom["translated"] == "My Secret Trap"
    # ECO suggestion should still be exposed for one-click adoption in the UI
    assert r_custom["eco_suggestion"] is not None
    assert "Sizilianisch" in r_custom["eco_suggestion"]

    # Mixed-language guard: German label when translating EN -> DE stays intact
    r_mixed = translate_variation_name("Italienisch", "en", "de", allow_web=False)
    assert r_mixed["translated"] == "Italienisch"


def test_preview_and_apply_on_isolated_repertoire_db():
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.db.models import Move, Position
    from opening_fenix.core.utils import get_repertoire_db_path

    repo_name = "TestVarTranslateRepo"
    db_path = get_repertoire_db_path(repo_name)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        start_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
        e4_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"
        fr_fen = "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -"
        adv_fen = "rnbqkbnr/ppp2ppp/4p3/3pP3/3P4/8/PPP2PPP/RNBQKBNR b KQkq -"

        p_start = Position(fen=start_fen)
        p_e4 = Position(fen=e4_fen)
        p_fr = Position(fen=fr_fen, variation_1="Französisch")
        p_adv = Position(fen=adv_fen, variation_2=json.dumps({"de": "Vorstoßvariante", "fr": "Variante d'avance"}, ensure_ascii=False))
        session.add_all([p_start, p_e4, p_fr, p_adv])
        session.flush()

        session.add_all([
            Move(from_position_id=p_start.id, to_position_id=p_e4.id, san="e4", uci="e2e4"),
            Move(from_position_id=p_e4.id, to_position_id=p_fr.id, san="e6", uci="e7e6"),
            Move(from_position_id=p_fr.id, to_position_id=p_adv.id, san="e5", uci="e4e5"),
        ])
        session.commit()
    finally:
        session.close()
        db.close()

    ok, err, rows = preview_repertoire_variation_translations(
        repo_name, src_lang="de", tgt_lang="en", overwrite=False, allow_web=False
    )
    assert ok is True
    assert err == ""
    assert len(rows) == 2

    by_src = {r["src_text"]: r for r in rows}
    assert by_src["Französisch"]["proposed_target"] == "French Defense"
    assert by_src["Vorstoßvariante"]["proposed_target"] == "Advance Variation"
    assert by_src["Französisch"]["move_path"] == "1.e4 e6"

    updates = [
        {"position_id": r["position_id"], "slot": r["slot"], "new_text": r["proposed_target"]}
        for r in rows
    ]
    ok_app, msg, cnt = apply_repertoire_variation_translations(repo_name, tgt_lang="en", updates=updates)
    assert ok_app is True
    assert cnt == 2

    # Verify DB preserved existing languages and rebuilt cached variation names
    db2 = DatabaseManager(db_path)
    s2 = db2.get_session()
    try:
        p_fr_after = s2.query(Position).filter_by(fen="rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -").first()
        d_fr = json.loads(p_fr_after.variation_1)
        assert d_fr["de"] == "Französisch"
        assert d_fr["en"] == "French Defense"

        p_adv_after = s2.query(Position).filter_by(fen="rnbqkbnr/ppp2ppp/4p3/3pP3/3P4/8/PPP2PPP/RNBQKBNR b KQkq -").first()
        d_adv = json.loads(p_adv_after.variation_2)
        assert d_adv["de"] == "Vorstoßvariante"
        assert d_adv["en"] == "Advance Variation"
        assert d_adv["fr"] == "Variante d'avance"
        assert p_adv_after.cached_v1 is not None
        assert "French Defense" in p_adv_after.cached_v1
    finally:
        s2.close()
        db2.close()


def test_variation_translation_dialog_smoke(qtbot):
    from opening_fenix.gui.dialogs.variation_translation_dialog import (
        VariationTranslationDialog,
        _COL_APPLY,
        _COL_SOURCE,
        _COL_TARGET,
    )

    dlg = VariationTranslationDialog("DemoRepo", auto_load=False)
    qtbot.addWidget(dlg)

    # Only DE and EN in language combos
    assert [dlg.combo_src.itemText(i) for i in range(dlg.combo_src.count())] == ["DE", "EN"]
    assert [dlg.combo_tgt.itemText(i) for i in range(dlg.combo_tgt.count())] == ["DE", "EN"]

    # 4 clean columns only (no Herkunft / Position)
    assert dlg.table.columnCount() == 4

    sample_rows = [
        {
            "position_id": 1,
            "fen": "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -",
            "move_path": "1.e4 e6",
            "slot": 1,
            "src_text": "Französisch",
            "existing_target": "",
            "proposed_target": "French Defense",
            "source_kind": "glossary",
            "eco_suggestion": "French Defense",
            "should_apply": True,
        },
        {
            "position_id": 2,
            "fen": "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq c6",
            "move_path": "1.e4 c5",
            "slot": 2,
            "src_text": "Sizilianisch",
            "existing_target": "Sicilian Defense",
            "proposed_target": "Sicilian Defense",
            "source_kind": "glossary",
            "eco_suggestion": "Sicilian Defense",
            "should_apply": False,
        },
    ]
    dlg.set_preview_rows(sample_rows)
    # 1 pending row + 1 section header row + 1 already-translated row
    assert dlg.table.rowCount() == 3
    assert dlg.btn_apply.isEnabled() is True

    # Row 0 is pending (editable & checked)
    assert dlg.table.item(0, _COL_SOURCE).text() == "Französisch"
    assert dlg.table.item(0, _COL_APPLY).checkState().name == "Checked"

    # Row 1 is section header span
    assert dlg.table.columnSpan(1, 0) == 4

    # Row 2 is already translated (unchecked & disabled, untouched)
    assert dlg.table.item(2, _COL_SOURCE).text() == "Sizilianisch"
    assert dlg.table.item(2, _COL_TARGET).text() == "Sicilian Defense"
    assert dlg.table.item(2, _COL_APPLY).checkState().name == "Unchecked"

    # Inline edit on pending row updates proposed_target and keeps checked
    dlg.table.item(0, _COL_TARGET).setText("My Edited Line")
    assert dlg._rows[0]["proposed_target"] == "My Edited Line"
    assert dlg.table.item(0, _COL_APPLY).checkState().name == "Checked"
