import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock

from PyQt6.QtCore import QUrl
from sqlalchemy import text

from opening_fenix.core.comment_collapse import (
    find_variation_entry_index,
    should_collapse_comment,
    truncate_comment_one_line,
)
from opening_fenix.core.db.database import DatabaseManager, _REPO_SCHEMA_VERSION, _USER_SCHEMA_VERSION
from opening_fenix.core.db.models import Base, UserBase, UserSeenComment
from opening_fenix.core.services.training_service import TrainingManager


def test_default_settings_all_auto_collapse_off():
    rm = MagicMock()
    rm.active_repertoire_name = "TestRepo"
    tm = TrainingManager("test_defaults_profile", rm)
    assert tm.get_setting("comment_collapse_before_variation_enabled") is False
    assert tm.get_setting("comment_collapse_ancestors_enabled") is False
    assert tm.get_setting("comment_collapse_session_duplicates_enabled") is False
    assert tm.get_setting("comment_collapse_min_length") == 150
    tm.user_db.close()


def test_schema_migrations_add_explanatory_and_seen_table(tmp_path):
    # Legacy repo DB missing is_explanatory_comment
    repo_db_path = tmp_path / "legacy_repo.db"
    conn = sqlite3.connect(repo_db_path)
    conn.execute("CREATE TABLE positions (id INTEGER PRIMARY KEY, fen VARCHAR UNIQUE NOT NULL, comment VARCHAR, analysis_depth INTEGER)")
    conn.execute("CREATE TABLE moves (id INTEGER PRIMARY KEY, from_position_id INTEGER, to_position_id INTEGER, uci VARCHAR, san VARCHAR, priority_score FLOAT, nag INTEGER)")
    conn.execute("CREATE TABLE repertoire_moves (id INTEGER PRIMARY KEY, move_id INTEGER, level INTEGER, is_active BOOLEAN)")
    conn.execute("CREATE TABLE repertoire_levels (id INTEGER PRIMARY KEY, name VARCHAR, \"order\" INTEGER, target_elo INTEGER)")
    conn.execute("CREATE TABLE lichess_data (id INTEGER PRIMARY KEY, fen VARCHAR, elo_range VARCHAR, moves_json VARCHAR, fetched_at DATETIME)")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()

    repo_db = DatabaseManager(str(repo_db_path), base=Base)
    with repo_db.engine.connect() as c:
        cols = {r[1] for r in c.execute(text("PRAGMA table_info(positions)")).fetchall()}
        ver = c.execute(text("PRAGMA user_version")).scalar()
    repo_db.close()
    assert "is_explanatory_comment" in cols
    assert ver == _REPO_SCHEMA_VERSION

    # Legacy user DB missing user_seen_comments
    user_db_path = tmp_path / "legacy_user.db"
    conn = sqlite3.connect(user_db_path)
    conn.execute("CREATE TABLE user_repertoire_settings (repertoire_name VARCHAR PRIMARY KEY, active_level INTEGER)")
    conn.execute("CREATE TABLE training_data (id INTEGER PRIMARY KEY, repertoire_name VARCHAR, fen VARCHAR, move_uci VARCHAR, box INTEGER, next_due DATETIME, streak INTEGER, last_review DATETIME)")
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()

    user_db = DatabaseManager(str(user_db_path), base=UserBase)
    with user_db.engine.connect() as c:
        tables = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
        ver = c.execute(text("PRAGMA user_version")).scalar()
    user_db.close()
    assert "user_seen_comments" in tables
    assert ver == _USER_SCHEMA_VERSION


def test_find_variation_entry_index_nested_and_multilingual():
    # 1. e4 (no var), 1... c6 (Caro-Kann), 2. d4 (Caro-Kann), 2... d5, 3. e5 (Advance)
    hist = [
        {"san": "e4", "variation_1": None},
        {"san": "c6", "variation_1": "Caro-Kann"},
        {"san": "d4", "cached_v1": "Caro-Kann"},
        {"san": "d5", "cached_v1": "Caro-Kann"},
        {"san": "e5", "cached_v1": "Caro-Kann", "variation_2": json.dumps({"de": "Vorstoß", "en": "Advance"})},
        {"san": "Bf5", "cached_v1": "Caro-Kann", "cached_v2": json.dumps({"de": "Vorstoß", "en": "Advance"})},
    ]
    entry_idx = find_variation_entry_index(hist)
    assert entry_idx == 4  # 3. e5 introduces Advance, so 1... c6 (index 1) is before it


def test_find_variation_entry_index_none_when_unnamed():
    hist = [{"san": "e4"}, {"san": "e5"}]
    assert find_variation_entry_index(hist) is None


def test_truncate_comment_one_line_word_boundary():
    long_text = "The Caro-Kann certainly belongs to the most respectable of the defenses one can play against 1.e4.\nSecond line."
    res = truncate_comment_one_line(long_text, max_chars=55)
    assert "\n" not in res
    assert len(res) <= 55
    assert res.startswith("The Caro-Kann")
    assert not res.endswith((" ", ",", "."))


def test_should_collapse_comment_rules_and_override():
    long_text = "A" * 180
    short_text = "Short note"

    # 1. Explanatory: first time expanded, second time collapsed
    assert should_collapse_comment(
        clean_text=short_text, move_idx=3, last_visible_idx=3, var_entry_idx=None,
        is_explanatory=True, already_seen_explanatory=False, already_seen_in_session=False,
    ) is False
    assert should_collapse_comment(
        clean_text=short_text, move_idx=3, last_visible_idx=3, var_entry_idx=None,
        is_explanatory=True, already_seen_explanatory=True, already_seen_in_session=False,
    ) is True

    # 2. Manual override always wins
    assert should_collapse_comment(
        manual_override=True,
        clean_text=long_text, move_idx=0, last_visible_idx=3, var_entry_idx=2,
        is_explanatory=True, already_seen_explanatory=True, already_seen_in_session=True,
        collapse_before_var=True, collapse_ancestors=True, collapse_session_dup=True,
    ) is False
    assert should_collapse_comment(
        manual_override=False,
        clean_text=short_text, move_idx=3, last_visible_idx=3, var_entry_idx=None,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=False,
    ) is True

    # 3. Before variation name (only when enabled and >= min_length)
    assert should_collapse_comment(
        clean_text=long_text, move_idx=1, last_visible_idx=4, var_entry_idx=3,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=False,
        collapse_before_var=False, min_length=150,
    ) is False
    assert should_collapse_comment(
        clean_text=long_text, move_idx=1, last_visible_idx=4, var_entry_idx=3,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=False,
        collapse_before_var=True, min_length=150,
    ) is True
    assert should_collapse_comment(
        clean_text=short_text, move_idx=1, last_visible_idx=4, var_entry_idx=3,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=False,
        collapse_before_var=True, min_length=150,
    ) is False

    # 4. Ancestors
    assert should_collapse_comment(
        clean_text=short_text, move_idx=1, last_visible_idx=3, var_entry_idx=None,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=False,
        collapse_ancestors=True,
    ) is True
    assert should_collapse_comment(
        clean_text=short_text, move_idx=3, last_visible_idx=3, var_entry_idx=None,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=False,
        collapse_ancestors=True,
    ) is False

    # 5. Session duplicate
    assert should_collapse_comment(
        clean_text=short_text, move_idx=3, last_visible_idx=3, var_entry_idx=None,
        is_explanatory=False, already_seen_explanatory=False, already_seen_in_session=True,
        collapse_session_dup=True,
    ) is True


def test_seen_explanatory_persists_and_resets_with_progress():
    rm = MagicMock()
    rm.active_repertoire_name = "CaroKann"
    tm = TrainingManager("test_seen_expl_profile", rm)
    fen = "rnbqkbnr/pp1ppppp/2p5/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"

    assert tm.has_seen_explanatory_comment("CaroKann", fen) is False
    tm.mark_explanatory_comment_seen("CaroKann", fen)
    assert tm.has_seen_explanatory_comment("CaroKann", fen) is True

    # Simulate fresh cache reload from DB
    tm._seen_comments_cache = None
    assert tm.has_seen_explanatory_comment("CaroKann", fen) is True
    assert tm.user_session.query(UserSeenComment).count() == 1

    ok, _ = tm.reset_repertoire_progress("CaroKann")
    assert ok is True
    assert tm.has_seen_explanatory_comment("CaroKann", fen) is False
    assert tm.user_session.query(UserSeenComment).count() == 0
    tm.user_db.close()


def test_on_notation_click_toggles_comment_without_opening_creator():
    from opening_fenix.gui.main_window import MainWindow

    fake = SimpleNamespace(
        _comment_expand_overrides={},
        _last_collapsed_state={"rnbqkbnr/pp1ppppp/2p5/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -": True},
        _last_notation_render_args=([{"san": "c6"}], True, True),
        update_notation_display=MagicMock(),
        open_creator_at_current_position=MagicMock(),
    )
    enc = bytes(QUrl.toPercentEncoding("rnbqkbnr/pp1ppppp/2p5/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -")).decode("ascii")
    MainWindow.on_notation_click(fake, QUrl(f"toggle-comment:{enc}"))

    assert fake._comment_expand_overrides["rnbqkbnr/pp1ppppp/2p5/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -"] is True
    fake.update_notation_display.assert_called_once_with(
        temp_hist=[{"san": "c6"}],
        reveal_move=True,
        highlight_last=True,
        preserve_scroll=True,
    )
    fake.open_creator_at_current_position.assert_not_called()
