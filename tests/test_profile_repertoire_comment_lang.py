import os
import pytest
import sqlite3
import json
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import UserBase, UserRepertoireSettings, Position, Metadata, Base
from opening_fenix.core.services.repertoire_core_service import (
    get_repertoire_comment_languages_fast,
    invalidate_repertoire_comment_languages_cache,
    _comment_languages_cache
)
from opening_fenix.core.services.training_service import TrainingManager
from opening_fenix.core.utils import parse_comment


def test_user_repertoire_settings_comment_language(tmp_path):
    """Test that UserRepertoireSettings stores and migrates comment_language."""
    db_file = str(tmp_path / "test_profile.db")
    db = DatabaseManager(db_file, base=UserBase)
    session = db.get_session()

    # Create new settings with comment_language
    urs = UserRepertoireSettings(repertoire_name="French Defense", active_level=2, comment_language="en")
    session.add(urs)
    session.commit()

    loaded = session.query(UserRepertoireSettings).filter_by(repertoire_name="French Defense").first()
    assert loaded is not None
    assert loaded.comment_language == "en"

    # Test default value
    urs_default = UserRepertoireSettings(repertoire_name="Caro-Kann")
    session.add(urs_default)
    session.commit()

    loaded_default = session.query(UserRepertoireSettings).filter_by(repertoire_name="Caro-Kann").first()
    assert loaded_default.comment_language == "auto"

    session.close()
    db.close()


def test_training_service_comment_language(tmp_path):
    """Test get_comment_language and set_comment_language on TrainingService."""
    db_file = str(tmp_path / "ts_profile.db")
    db = DatabaseManager(db_file, base=UserBase)

    ts = TrainingManager("TestProfile", None)
    ts.user_session = db.get_session()

    # Initial lookup returns 'auto'
    assert ts.get_comment_language("Sicilian") == "auto"

    # Set language to German
    ts.set_comment_language("de", "Sicilian")
    assert ts.get_comment_language("Sicilian") == "de"

    # Change to English
    ts.set_comment_language("en", "Sicilian")
    assert ts.get_comment_language("Sicilian") == "en"

    ts.user_session.close()
    db.close()


def test_get_repertoire_comment_languages_fast(tmp_path, monkeypatch):
    """Test low-CPU-cost lookup of available languages in a repertoire."""
    db_file = str(tmp_path / "repo_german_only.db")
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda name: db_file)

    # 1. Create a DB with only German comments
    db = DatabaseManager(db_file, base=Base)
    session = db.get_session()
    session.add(Position(fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1", comment="Solider Königsbauernzug."))
    session.commit()
    session.close()
    db.close()

    invalidate_repertoire_comment_languages_cache("repo_german_only")
    mtime_before = os.stat(db_file).st_mtime_ns
    langs = get_repertoire_comment_languages_fast("repo_german_only")
    assert langs == ["de"]

    # Verify reading did NOT mutate the synced repertoire DB file
    assert os.stat(db_file).st_mtime_ns == mtime_before
    with sqlite3.connect(db_file) as conn:
        c = conn.cursor()
        c.execute("SELECT value FROM metadata WHERE key = 'available_comment_languages'")
        assert c.fetchone() is None

    # 2. Add English comment to make it multilingual
    db = DatabaseManager(db_file, base=Base)
    session = db.get_session()
    session.add(Position(
        fen="rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 1",
        comment=json.dumps({"en": "Queen's pawn opening.", "de": "Damenbauern-Eröffnung."})
    ))
    # Clear metadata cache entry so it recomputes
    session.query(Metadata).filter_by(key="available_comment_languages").delete()
    session.commit()
    session.close()
    db.close()

    invalidate_repertoire_comment_languages_cache("repo_german_only")
    langs_multi = get_repertoire_comment_languages_fast("repo_german_only")
    assert sorted(langs_multi) == ["de", "en"]


def test_parse_comment_no_cross_language_fallback():
    """Verify that comments strictly show only the selected language."""
    multi_comment = json.dumps({"de": "Guter Springerzug.", "en": "Good knight move."})
    de_only = json.dumps({"de": "Nur auf Deutsch vorhanden."})
    en_only = json.dumps({"en": "Only available in English."})

    # When target is German:
    assert parse_comment(multi_comment, "de") == "Guter Springerzug."
    assert parse_comment(de_only, "de") == "Nur auf Deutsch vorhanden."
    assert parse_comment(en_only, "de") == ""  # NO FALLBACK to English!

    # When target is English:
    assert parse_comment(multi_comment, "en") == "Good knight move."
    assert parse_comment(en_only, "en") == "Only available in English."
    assert parse_comment(de_only, "en") == ""  # NO FALLBACK to German!

    # When requesting an unsupported language (e.g., Spanish):
    assert parse_comment(multi_comment, "es") == ""


def test_parse_comment_all_languages():
    """Verify that 'all' comment language returns all available translations formatted."""
    multi_comment = json.dumps({"de": "Guter Springerzug.", "en": "Good knight move."})
    de_only = json.dumps({"de": "Nur auf Deutsch vorhanden."})
    en_only = json.dumps({"en": "Only available in English."})
    plain = "Klassischer Zug."
    pgn_tagged = "[:de] Text DE [:en] Text EN"

    # Multi: returns [DE] first, then [EN]
    parsed_multi = parse_comment(multi_comment, "all")
    assert "[DE] Guter Springerzug." in parsed_multi
    assert "[EN] Good knight move." in parsed_multi
    lines = parsed_multi.split("\n")
    assert lines[0] == "[DE] Guter Springerzug."
    assert lines[1] == "[EN] Good knight move."

    # Single-language in JSON
    assert parse_comment(de_only, "all") == "[DE] Nur auf Deutsch vorhanden."
    assert parse_comment(en_only, "all") == "[EN] Only available in English."

    # Plain text comment
    assert parse_comment(plain, "all") == "Klassischer Zug."

    # PGN tagged
    parsed_pgn = parse_comment(pgn_tagged, "all")
    assert "[DE] Text DE" in parsed_pgn
    assert "[EN] Text EN" in parsed_pgn


def test_training_service_comment_language_all(tmp_path):
    """Test setting and getting 'all' language in TrainingService."""
    db_file = str(tmp_path / "ts_profile_all.db")
    db = DatabaseManager(db_file, base=UserBase)

    ts = TrainingManager("TestProfile", None)
    ts.user_session = db.get_session()

    ts.set_comment_language("all", "French Defense")
    assert ts.get_comment_language("French Defense") == "all"

    ts.user_session.close()
    db.close()


def test_repertoire_card_comment_lang_labels_and_tooltip(qtbot, monkeypatch):
    """Test that RepertoireConfigCard displays clear comment-language labels and tooltip in DE and EN."""
    from types import SimpleNamespace
    from opening_fenix.core.translation import translator
    from opening_fenix.gui.dialogs.unified_settings_dialog import RepertoireConfigCard

    monkeypatch.setattr(
        "opening_fenix.core.services.repertoire_core_service.get_repertoire_card_meta_fast",
        lambda repo_name: ([{"order": 1, "name": "Grundlagen", "target_elo": 1500}], ["de", "en", "fr"]),
    )

    dummy_tm = SimpleNamespace(
        get_active_level=lambda repo: 1,
        get_comment_language=lambda repo: "auto",
    )
    dummy_parent = SimpleNamespace(
        main_window=SimpleNamespace(training_manager=dummy_tm),
        selected_trainer_repo=None,
    )

    prev_lang = translator.current_lang
    try:
        translator.load_language("de")
        card = RepertoireConfigCard("1... e5 Gus", True, dummy_parent)
        qtbot.addWidget(card)

        items_de = [(card.combo_lang.itemText(i), card.combo_lang.itemData(i)) for i in range(card.combo_lang.count())]
        assert items_de == [
            ("💬 Kommentare: Auto (DE)", "auto"),
            ("💬 Kommentare: Alle", "all"),
            ("💬 Kommentare: Deutsch", "de"),
            ("💬 Kommentare: Englisch", "en"),
            ("💬 Kommentare: FR", "fr"),
        ]
        assert "DE" in card.combo_lang.toolTip()
        assert "Zugkommentare" in card.combo_lang.toolTip()

        translator.load_language("en")
        card.populate_comment_languages(prefetched_langs=["de", "en", "fr"])
        items_en = [(card.combo_lang.itemText(i), card.combo_lang.itemData(i)) for i in range(card.combo_lang.count())]
        assert items_en == [
            ("💬 Comments: Auto (EN)", "auto"),
            ("💬 Comments: All", "all"),
            ("💬 Comments: German", "de"),
            ("💬 Comments: English", "en"),
            ("💬 Comments: FR", "fr"),
        ]
        assert "EN" in card.combo_lang.toolTip()
        assert "move comments" in card.combo_lang.toolTip()

        card.populate_comment_languages(prefetched_langs=["de"])
        assert card.combo_lang.itemText(0) == "💬 Comments: Auto (DE)"
        assert "EN" in card.combo_lang.toolTip()
        assert "DE" in card.combo_lang.toolTip()
        assert "no EN comments" in card.combo_lang.toolTip()
        assert "currently: DE" not in card.combo_lang.toolTip()

        card.populate_comment_languages(prefetched_langs=[])
        assert card.combo_lang.itemText(0) == "💬 No comments"
        assert not card.combo_lang.isEnabled()
    finally:
        translator.load_language(prev_lang)


def test_resolve_auto_comment_language():
    """Auto language should fall back to an available course language if app language is missing."""
    from opening_fenix.core.utils import resolve_auto_comment_language

    # App is German, course only has English comments -> English
    assert resolve_auto_comment_language("de", ["en"]) == "en"
    # App is German, course has both German and English -> German
    assert resolve_auto_comment_language("de", ["de", "en"]) == "de"
    # App is French, course has Spanish & English with repo_meta_lang='es' -> Spanish
    assert resolve_auto_comment_language("fr", ["es", "en"], repo_meta_lang="es") == "es"
    # App is French, course has German & English, no repo_meta_lang -> English
    assert resolve_auto_comment_language("fr", ["de", "en"], repo_meta_lang="auto") == "en"
    # App is French, course only has German -> German
    assert resolve_auto_comment_language("fr", ["de"]) == "de"
    # Empty available_langs -> falls back to app_lang
    assert resolve_auto_comment_language("de", []) == "de"


def test_main_window_get_effective_comment_language_auto_fallback(monkeypatch):
    """MainWindow.get_effective_comment_language should fall back to available course language in auto mode."""
    from types import SimpleNamespace
    from opening_fenix.core.translation import translator
    from opening_fenix.gui.main_window import MainWindow

    monkeypatch.setattr(
        "opening_fenix.core.services.repertoire_core_service.get_repertoire_comment_languages_fast",
        lambda repo_name: ["en"] if repo_name == "EnglishOnlyCourse" else ["de", "en"],
    )

    dummy_self = SimpleNamespace(
        repertoire_manager=SimpleNamespace(active_repertoire_name="EnglishOnlyCourse", repo_session=None),
        training_manager=SimpleNamespace(
            get_comment_language=lambda repo: "auto",
            get_setting=lambda key: "auto" if key == "comment_language" else "de",
        ),
    )

    prev_lang = translator.current_lang
    try:
        translator.current_lang = "de"
        assert MainWindow.get_effective_comment_language(dummy_self) == "en"

        dummy_self.repertoire_manager.active_repertoire_name = "BilingualCourse"
        assert MainWindow.get_effective_comment_language(dummy_self) == "de"
    finally:
        translator.current_lang = prev_lang


def test_stale_comment_languages_cache_repairs_automatically(tmp_path, monkeypatch):
    """Legacy pre-v3 available_comment_languages metadata is ignored on read without mutating the .db file."""
    from opening_fenix.core.services.repertoire_core_service import (
        get_repertoire_card_meta_fast,
        get_repertoire_comment_language_stats_fast,
        _levels_cache,
    )

    db_file = str(tmp_path / "stale_cache_repo.db")
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda name: db_file)

    db = DatabaseManager(db_file, base=Base)
    session = db.get_session()
    session.add(Position(
        fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",
        comment=json.dumps({"de": "Königsbauer", "en": "King's pawn"}),
    ))
    session.add(Metadata(key="available_comment_languages", value=json.dumps(["de"])))
    session.commit()
    session.close()
    db.close()

    invalidate_repertoire_comment_languages_cache("stale_cache_repo")
    _levels_cache.clear()
    mtime_before = os.stat(db_file).st_mtime_ns

    _, langs = get_repertoire_card_meta_fast("stale_cache_repo")
    assert sorted(langs) == ["de", "en"]
    stats = get_repertoire_comment_language_stats_fast("stale_cache_repo")
    assert stats["overall"] == {"total": 1, "langs": {"de": 1, "en": 1}}

    # Reading must NOT mutate the repertoire DB (avoids spurious Cloud Sync re-uploads)
    assert os.stat(db_file).st_mtime_ns == mtime_before
    with sqlite3.connect(db_file) as conn:
        meta = dict(conn.execute("SELECT key, value FROM metadata").fetchall())
        assert "available_comment_languages_ver" not in meta
        assert "available_comment_language_stats" not in meta

    # Also verify legacy v2 metadata without available_comment_language_stats computes fresh v3 stats
    with sqlite3.connect(db_file) as conn:
        conn.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('available_comment_languages_ver', '2')")
        conn.execute("DELETE FROM metadata WHERE key = 'available_comment_language_stats'")
        conn.commit()
    invalidate_repertoire_comment_languages_cache("stale_cache_repo")
    _levels_cache.clear()
    mtime_v2 = os.stat(db_file).st_mtime_ns
    _, langs_v2 = get_repertoire_card_meta_fast("stale_cache_repo")
    assert sorted(langs_v2) == ["de", "en"]
    stats_v2 = get_repertoire_comment_language_stats_fast("stale_cache_repo")
    assert stats_v2["overall"] == {"total": 1, "langs": {"de": 1, "en": 1}}
    assert os.stat(db_file).st_mtime_ns == mtime_v2


def test_copy_repertoire_comments_invalidates_comment_lang_cache(tmp_path, monkeypatch):
    """Copying comments to a new language immediately updates cached available_comment_languages."""
    from opening_fenix.core.services.repertoire_core_service import copy_repertoire_comments

    db_file = str(tmp_path / "copy_langs_repo.db")
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda name: db_file)
    monkeypatch.setattr("opening_fenix.core.utils.get_repertoire_db_path", lambda name: db_file)

    db = DatabaseManager(db_file, base=Base)
    session = db.get_session()
    session.add(Position(
        fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",
        comment="Solider Zug.",
    ))
    session.commit()
    session.close()
    db.close()

    invalidate_repertoire_comment_languages_cache("copy_langs_repo")
    assert get_repertoire_comment_languages_fast("copy_langs_repo") == ["de"]

    ok, _, count = copy_repertoire_comments("copy_langs_repo", "de", "en")
    assert ok is True
    assert count == 1
    assert get_repertoire_comment_languages_fast("copy_langs_repo") == ["de", "en"]


def test_resolve_auto_comment_language_coverage_threshold():
    """Auto language requires >= 50% coverage in active level (or overall), else picks dominant language."""
    from opening_fenix.core.utils import resolve_auto_comment_language

    # Scenario 1: 3 DE vs 6913 EN -> EN even though app_lang is DE
    stats_few_de = {
        "overall": {"total": 6916, "langs": {"de": 3, "en": 6913}},
        "by_level": {"1": {"total": 638, "langs": {"de": 1, "en": 637}}},
    }
    assert resolve_auto_comment_language("de", ["de", "en"], comment_stats=stats_few_de, active_level=1) == "en"
    assert resolve_auto_comment_language("de", ["de", "en"], comment_stats=stats_few_de, active_level=999) == "en"

    # Exactly 50% -> selects app_lang; 49% -> falls back to dominant
    assert resolve_auto_comment_language(
        "de", ["de", "en"], comment_stats={"overall": {"total": 100, "langs": {"de": 50, "en": 100}}, "by_level": {}}
    ) == "de"
    assert resolve_auto_comment_language(
        "de", ["de", "en"], comment_stats={"overall": {"total": 100, "langs": {"de": 49, "en": 100}}, "by_level": {}}
    ) == "en"

    # Stale repo_meta_lang below 50% is skipped in favor of dominant language
    assert resolve_auto_comment_language(
        "fr",
        ["de", "en"],
        repo_meta_lang="de",
        comment_stats={"overall": {"total": 100, "langs": {"de": 10, "en": 95}}, "by_level": {}},
    ) == "en"

    # Pseudo-key 'all' is ignored; tie-breaking prefers app_lang/meta_lang/en/alpha
    assert resolve_auto_comment_language(
        "fr",
        ["all", "de", "es"],
        comment_stats={"overall": {"total": 10, "langs": {"all": 10, "de": 4, "es": 4}}, "by_level": {}},
    ) == "de"


def test_level_aware_comment_stats_end_to_end_and_cache(tmp_path, monkeypatch):
    """End-to-end DB tests for Scenarios 1 & 2, single-language fast path, and zero-I/O cache hits."""
    from opening_fenix.core.db.models import Move, RepertoireMove, RepertoireLevel
    from opening_fenix.core.services.repertoire_core_service import (
        get_repertoire_comment_language_stats_fast,
        get_repertoire_card_meta_fast,
        _levels_cache,
    )
    from opening_fenix.core.utils import resolve_auto_comment_language

    def _build_repo(db_file, level1_comments, level2_comments):
        db = DatabaseManager(str(db_file), base=Base)
        s = db.get_session()
        s.add_all([
            RepertoireLevel(name="Basics", order=1, target_elo=1500),
            RepertoireLevel(name="Deep", order=2, target_elo=2200),
        ])
        root = Position(fen="start_root")
        s.add(root)
        s.flush()
        idx = 0
        for lvl, comments in [(1, level1_comments), (2, level2_comments)]:
            for c_str in comments:
                idx += 1
                p = Position(fen=f"fen_{lvl}_{idx}", comment=c_str)
                s.add(p)
                s.flush()
                m = Move(from_position_id=root.id, to_position_id=p.id, uci=f"a{idx}", san=f"a{idx}")
                s.add(m)
                s.flush()
                s.add(RepertoireMove(move_id=m.id, level=lvl, is_active=True))
        s.commit()
        s.close()
        db.close()

    # Scenario 1 (1.e4-style): 1 DE + 10 EN in Lvl 1; 1 DE + 10 EN in Lvl 2
    db1 = tmp_path / "scenario1.db"
    _build_repo(
        db1,
        [json.dumps({"de": "d1", "en": "e1"})] + [json.dumps({"en": f"e1_{i}"}) for i in range(9)],
        [json.dumps({"de": "d2", "en": "e2"})] + [json.dumps({"en": f"e2_{i}"}) for i in range(9)],
    )
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda name: str(db1))
    invalidate_repertoire_comment_languages_cache("s1")
    stats1 = get_repertoire_comment_language_stats_fast("s1")
    assert resolve_auto_comment_language("de", ["de", "en"], comment_stats=stats1, active_level=1) == "en"
    assert resolve_auto_comment_language("de", ["de", "en"], comment_stats=stats1, active_level=2) == "en"
    assert resolve_auto_comment_language("de", ["de", "en"], comment_stats=stats1, active_level=999) == "en"

    # Scenario 2 (Gawain-style): Lvl 1 has 4 DE / 5 total (80%); Lvl 2 adds 20 EN-only -> 4/25 (16%)
    db2 = tmp_path / "scenario2.db"
    _build_repo(
        db2,
        [json.dumps({"de": f"d{i}", "en": f"e{i}"}) for i in range(4)] + [json.dumps({"en": "e_only"})],
        [json.dumps({"en": f"deep_{i}"}) for i in range(20)],
    )
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda name: str(db2))
    invalidate_repertoire_comment_languages_cache("s2")
    _levels_cache.clear()
    _, langs2 = get_repertoire_card_meta_fast("s2")
    assert langs2 == ["de", "en"]
    stats2 = get_repertoire_comment_language_stats_fast("s2")
    assert stats2["by_level"]["1"] == {"total": 5, "langs": {"de": 4, "en": 5}}
    assert stats2["by_level"]["2"] == {"total": 25, "langs": {"de": 4, "en": 25}}
    assert resolve_auto_comment_language("de", langs2, comment_stats=stats2, active_level=1) == "de"
    assert resolve_auto_comment_language("de", langs2, comment_stats=stats2, active_level=2) == "en"
    assert resolve_auto_comment_language("de", langs2, comment_stats=stats2, active_level=999) == "en"

    # Zero-I/O memory cache hit after warm-up
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should not hit SQLite")))
    assert get_repertoire_card_meta_fast("s2")[1] == ["de", "en"]
    assert get_repertoire_comment_language_stats_fast("s2")["by_level"]["1"]["langs"]["de"] == 4

    # Single-language fast path skips by_level scan
    monkeypatch.undo()
    db3 = tmp_path / "single_lang.db"
    _build_repo(db3, [json.dumps({"en": "e1"})], [json.dumps({"en": "e2"})])
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda name: str(db3))
    invalidate_repertoire_comment_languages_cache("s3")
    stats3 = get_repertoire_comment_language_stats_fast("s3")
    assert stats3["overall"] == {"total": 2, "langs": {"en": 2}}
    assert stats3["by_level"] == {}


def test_main_window_and_card_level_aware_auto_language(qtbot, monkeypatch):
    """MainWindow.get_effective_comment_language and RepertoireConfigCard react to active level."""
    from types import SimpleNamespace
    from opening_fenix.core.translation import translator
    from opening_fenix.gui.main_window import MainWindow
    from opening_fenix.gui.dialogs.unified_settings_dialog import RepertoireConfigCard

    gawain_stats = {
        "overall": {"total": 7334, "langs": {"de": 140, "en": 7332}},
        "by_level": {
            "1": {"total": 225, "langs": {"de": 139, "en": 223}},
            "2": {"total": 1327, "langs": {"de": 140, "en": 1325}},
        },
    }
    monkeypatch.setattr(
        "opening_fenix.core.services.repertoire_core_service.get_repertoire_comment_languages_fast",
        lambda repo_name: ["de", "en"],
    )
    monkeypatch.setattr(
        "opening_fenix.core.services.repertoire_core_service.get_repertoire_comment_language_stats_fast",
        lambda repo_name: gawain_stats,
    )
    monkeypatch.setattr(
        "opening_fenix.core.services.repertoire_core_service.get_cached_repertoire_comment_language_stats",
        lambda repo_name: gawain_stats,
    )
    monkeypatch.setattr(
        "opening_fenix.core.services.repertoire_core_service.get_repertoire_card_meta_fast",
        lambda repo_name: (
            [
                {"order": 1, "name": "Grundlagen", "target_elo": 1500},
                {"order": 2, "name": "Erweiterte Basics", "target_elo": 1800},
            ],
            ["de", "en"],
        ),
    )

    state = {"level": 1}
    dummy_tm = SimpleNamespace(
        get_comment_language=lambda repo: "auto",
        get_setting=lambda key: "auto" if key == "comment_language" else "de",
        get_active_level=lambda repo: state["level"],
        set_active_level=lambda lvl, repo: state.__setitem__("level", lvl),
    )
    dummy_mw = SimpleNamespace(
        repertoire_manager=SimpleNamespace(active_repertoire_name="GawainTest", repo_session=None),
        training_manager=dummy_tm,
    )

    prev_lang = translator.current_lang
    try:
        translator.load_language("de")
        assert MainWindow.get_effective_comment_language(dummy_mw) == "de"
        state["level"] = 2
        assert MainWindow.get_effective_comment_language(dummy_mw) == "en"

        state["level"] = 1
        card = RepertoireConfigCard("GawainTest", True, SimpleNamespace(main_window=dummy_mw, selected_trainer_repo=None))
        qtbot.addWidget(card)
        assert card.combo_lang.itemText(0) == "💬 Kommentare: Auto (DE)"

        card.combo_level.setCurrentIndex(1)
        assert card.combo_lang.itemText(0) == "💬 Kommentare: Auto (EN)"
        assert "11%" in card.combo_lang.toolTip()
    finally:
        translator.load_language(prev_lang)
