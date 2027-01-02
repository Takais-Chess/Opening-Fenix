import datetime
import io
import json
import os
from unittest.mock import patch

import chess
import pytest

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import (
    Base,
    GameSyncCursor,
    ImportedGame,
    Metadata,
    Move,
    Position,
    RepertoireMove,
    TrainingData,
    UserBase,
    UserDeviationItem,
    UserRepertoireSettings,
)
from opening_fenix.core.services import game_deviation_service, game_fetch_service
from opening_fenix.core.services.game_fetch_service import OnlineGameRecord, parse_username_list
from opening_fenix.core.services.repertoire_core_service import create_empty_repertoire
from opening_fenix.core.services.training_service import TrainingManager
from opening_fenix.core.repertoire import RepertoireManager
from opening_fenix.core.utils import get_repertoire_db_path, get_user_dir


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200):
        self._buf = io.BytesIO(body)
        self.status = status

    def read(self):
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _seed_repertoire_lines(repo_name: str, color: str, lines_with_level, good_moves_map=None):
    """Creates a minimal repertoire DB with the given list of (uci_line, level) pairs."""
    create_empty_repertoire(repo_name, color=color)
    db_path = get_repertoire_db_path(repo_name)
    db = DatabaseManager(db_path, base=Base)
    sess = db.get_session()
    try:
        meta = sess.query(Metadata).filter_by(key="color").first()
        if meta:
            meta.value = color
        else:
            sess.add(Metadata(key="color", value=color))

        pos_cache = {}

        def _get_pos(fen_str):
            p = pos_cache.get(fen_str)
            if p is None:
                p = sess.query(Position).filter_by(fen=fen_str).first()
            if p is None:
                gm = None
                if good_moves_map:
                    f4 = " ".join(fen_str.split()[:4])
                    if f4 in good_moves_map:
                        gm = json.dumps(good_moves_map[f4])
                p = Position(fen=fen_str, good_moves=gm)
                sess.add(p)
                sess.flush()
            pos_cache[fen_str] = p
            return p

        for uci_line, lvl in lines_with_level:
            board = chess.Board()
            for uci in uci_line:
                from_pos = _get_pos(board.fen())
                mv = chess.Move.from_uci(uci)
                san = board.san(mv)
                board.push(mv)
                to_pos = _get_pos(board.fen())
                m_row = sess.query(Move).filter_by(from_position_id=from_pos.id, uci=uci).first()
                if m_row is None:
                    m_row = Move(from_position_id=from_pos.id, to_position_id=to_pos.id, uci=uci, san=san)
                    sess.add(m_row)
                    sess.flush()
                rm = sess.query(RepertoireMove).filter_by(move_id=m_row.id).first()
                if rm is None:
                    sess.add(RepertoireMove(move_id=m_row.id, level=lvl, is_active=True))
        sess.commit()
    finally:
        sess.close()
        db.close()
    return db_path


def _make_training_manager(profile_name: str, visible_repos=None):
    rm = RepertoireManager(profile_name=profile_name)
    tm = TrainingManager(profile_name=profile_name, repertoire_manager=rm)
    for r in (visible_repos or []):
        tm.set_repo_visibility(r, True)
    return rm, tm


# ─── 1. Fetcher & Parser Tests ──────────────────────────────────────────────

def test_parse_username_list_dedup_and_order():
    assert parse_username_list("Alice, bob\nalice; CHARLIE, ") == ["Alice", "bob", "CHARLIE"]
    assert parse_username_list(["One", "one, two", "", None]) == ["One", "two"]


def test_fetch_lichess_games_parses_ndjson_and_filters_variants():
    ts_ms = int(datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
    standard_game = {
        "id": "abc12345",
        "variant": "standard",
        "perf": "blitz",
        "createdAt": ts_ms,
        "lastMoveAt": ts_ms,
        "winner": "white",
        "players": {
            "white": {"user": {"id": "alice", "name": "Alice"}, "rating": 1800},
            "black": {"user": {"id": "bob", "name": "Bob"}, "rating": 1790},
        },
        "moves": "e4 e5 Nf3 Nc6 Bb5",
    }
    crazyhouse_game = dict(standard_game, id="skip999", variant="crazyhouse")
    payload = (json.dumps(standard_game) + "\n" + json.dumps(crazyhouse_game) + "\n").encode("utf-8")

    with patch("opening_fenix.core.services.game_fetch_service.safe_urlopen", return_value=_FakeResp(payload)) as mock_open:
        games = game_fetch_service.fetch_lichess_games(
            "Alice",
            since_dt=datetime.datetime(2026, 12, 19, 0, 0),
            time_controls=["blitz", "rapid"],
        )
    assert mock_open.called
    assert len(games) == 1
    g = games[0]
    assert g.platform == "lichess"
    assert g.external_game_id == "abc12345"
    assert g.user_color == "w"
    assert g.result == "win"
    assert g.opponent_name == "Bob"
    assert g.opponent_rating == 1790
    assert g.uci_moves == ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5"]


def test_fetch_chesscom_games_respects_archives_and_rules():
    ts_new = int(datetime.datetime(2026, 12, 20, 14, 0, tzinfo=datetime.timezone.utc).timestamp())
    ts_old = int(datetime.datetime(2026, 10, 1, 14, 0, tzinfo=datetime.timezone.utc).timestamp())

    archives = {
        "archives": [
            "https://api.chess.com/pub/player/alice/games/2026/10",
            "https://api.chess.com/pub/player/alice/games/2026/12",
        ]
    }
    dec_games = {
        "games": [
            {
                "uuid": "cc-1",
                "url": "https://www.chess.com/game/live/1",
                "rules": "chess",
                "time_class": "rapid",
                "end_time": ts_new,
                "white": {"username": "Bob", "rating": 1650, "result": "win"},
                "black": {"username": "Alice", "rating": 1660, "result": "resigned"},
                "pgn": '[Event "Live"]\n\n1. e4 c5 2. Nf3 d6 3. d4 cxd4 *',
            },
            {
                "uuid": "cc-960",
                "url": "https://www.chess.com/game/live/2",
                "rules": "chess960",
                "time_class": "rapid",
                "end_time": ts_new,
                "white": {"username": "Alice", "result": "win"},
                "black": {"username": "Bob", "result": "resigned"},
                "pgn": "1. e4 e5 *",
            },
            {
                "uuid": "cc-bullet",
                "url": "https://www.chess.com/game/live/3",
                "rules": "chess",
                "time_class": "bullet",
                "end_time": ts_new,
                "white": {"username": "Alice", "result": "win"},
                "black": {"username": "Bob", "result": "resigned"},
                "pgn": "1. e4 e5 *",
            },
            {
                "uuid": "cc-too-old",
                "url": "https://www.chess.com/game/live/4",
                "rules": "chess",
                "time_class": "rapid",
                "end_time": ts_old,
                "white": {"username": "Alice", "result": "win"},
                "black": {"username": "Bob", "result": "resigned"},
                "pgn": "1. e4 e5 *",
            },
        ]
    }
    called_urls = []

    def _fake_open(req, timeout=15):
        called_urls.append(req.full_url)
        if req.full_url.endswith("/archives"):
            return _FakeResp(json.dumps(archives).encode("utf-8"))
        if req.full_url.endswith("/2026/12"):
            return _FakeResp(json.dumps(dec_games).encode("utf-8"))
        raise AssertionError(f"Should not fetch older archive: {req.full_url}")

    with patch("opening_fenix.core.services.game_fetch_service.safe_urlopen", side_effect=_fake_open):
        games = game_fetch_service.fetch_chesscom_games(
            "Alice",
            since_dt=datetime.datetime(2026, 12, 1, 0, 0),
            time_controls=["rapid", "blitz"],
        )

    assert len(games) == 1
    assert games[0].external_game_id == "cc-1"
    assert games[0].user_color == "b"
    assert games[0].result == "loss"
    assert games[0].uci_moves[:4] == ["e2e4", "c7c5", "g1f3", "d7d6"]
    assert all("/2026/10" not in u for u in called_urls)


# ─── 2. Deviation Matching, Start Dates & Grouping ──────────────────────────

def test_repertoire_matching_threshold_good_moves_and_grouping():
    _seed_repertoire_lines(
        "ItalianWhite",
        "w",
        [
            (["e2e4", "e7e5", "g1f3", "b8c6", "f1c4"], 1),
            (["e2e4", "e7e5", "g1f3", "b8c6", "f1b5"], 2),  # Higher-level repertoire line
        ],
    )
    # Position after 1.e4 e5 2.Nf3 Nc6 -> mark 3.d4 as engine good_move (NOT in repertoire!)
    b = chess.Board()
    for u in ["e2e4", "e7e5", "g1f3", "b8c6"]:
        b.push(chess.Move.from_uci(u))
    alt_fen4 = " ".join(b.fen().split()[:4])
    book = game_deviation_service.load_repertoire_book_index("ItalianWhite", active_level=1)
    assert book is not None
    book.good_moves_by_fen[alt_fen4] = {"d2d4"}

    # Unrelated opening (1.d4) -> unmatched (not a false Move-1 error!)
    g_unrel = OnlineGameRecord(
        "lichess", "alice", "g0", datetime.datetime(2026, 12, 20, 10, 0), "w",
        uci_moves=["d2d4", "d7d5", "c2c4"],
    )
    res0 = game_deviation_service.analyze_game_against_repertoires(g_unrel, {"ItalianWhite": book}, min_book_plies=2)
    assert res0.deviation_type == "unmatched"

    # Higher-level repertoire move (3.Bb5 in Level 2) -> NOT flagged as deviation
    g_alt = OnlineGameRecord(
        "lichess", "alice", "g1", datetime.datetime(2026, 12, 20, 11, 0), "w",
        uci_moves=["e2e4", "e7e5", "g1f3", "b8c6", "f1b5"],
    )
    res1 = game_deviation_service.analyze_game_against_repertoires(g_alt, {"ItalianWhite": book}, min_book_plies=2)
    assert res1.deviation_type == "none"

    # Engine good_move OUTSIDE repertoire (3.d4 instead of 3.Bc4) -> MUST be flagged as user deviation!
    g_dev = OnlineGameRecord(
        "lichess", "alice", "g2", datetime.datetime(2026, 12, 20, 12, 0), "w",
        uci_moves=["e2e4", "e7e5", "g1f3", "b8c6", "d2d4"],
    )
    res2 = game_deviation_service.analyze_game_against_repertoires(g_dev, {"ItalianWhite": book}, min_book_plies=2)
    assert res2.deviation_type == "user"
    assert res2.matched_repertoire == "ItalianWhite"
    assert res2.expected_uci == "f1c4"
    assert res2.played_uci == "d2d4"

    # Opponent deviation (2...Nf6 instead of 2...Nc6)
    g_opp = OnlineGameRecord(
        "lichess", "alice", "g3", datetime.datetime(2026, 12, 20, 13, 0), "w",
        uci_moves=["e2e4", "e7e5", "g1f3", "g8f6"],
    )
    res3 = game_deviation_service.analyze_game_against_repertoires(g_opp, {"ItalianWhite": book}, min_book_plies=2)
    assert res3.deviation_type == "opponent"
    assert res3.played_uci == "g8f6"


def test_sync_per_repo_start_dates_and_reopen_on_newer_mistake():
    _seed_repertoire_lines("ItalianWhite", "w", [(["e2e4", "e7e5", "g1f3", "b8c6", "f1c4"], 1)])
    rm, tm = _make_training_manager("AliceProf", visible_repos=["ItalianWhite"])
    tm.close()
    rm.close()

    g_before = OnlineGameRecord(
        "lichess", "alice", "old1", datetime.datetime(2026, 12, 10, 10, 0), "w",
        opponent_name="OldOpp", time_control="blitz", result="loss",
        game_url="https://lichess.org/old1", uci_moves=["e2e4", "e7e5", "g1f3", "b8c6", "d2d4"],
    )
    g_after1 = OnlineGameRecord(
        "lichess", "alice", "new1", datetime.datetime(2026, 12, 18, 10, 0), "w",
        opponent_name="Opp1", time_control="blitz", result="loss",
        game_url="https://lichess.org/new1", uci_moves=["e2e4", "e7e5", "g1f3", "b8c6", "d2d4"],
    )
    g_after2 = OnlineGameRecord(
        "chesscom", "alice_cc", "new2", datetime.datetime(2026, 12, 20, 10, 0), "w",
        opponent_name="Opp2", time_control="rapid", result="loss",
        game_url="https://chess.com/game/new2", uci_moves=["e2e4", "e7e5", "g1f3", "b8c6", "a2a3"],
    )
    settings = {
        "game_sync_lichess_usernames": ["alice"],
        "game_sync_lichess_use_token": False,
        "game_sync_chesscom_usernames": ["alice_cc"],
        "game_sync_since_date": "2026-12-01",
        "game_sync_repo_since_dates": {"ItalianWhite": "2026-12-15"},
        "game_sync_time_controls": ["blitz", "rapid"],
    }

    with patch("opening_fenix.core.services.game_deviation_service.fetch_lichess_games", return_value=[g_before, g_after1]), \
         patch("opening_fenix.core.services.game_deviation_service.fetch_chesscom_games", return_value=[]):
        summary = game_deviation_service.sync_online_games_for_profile("AliceProf", settings, force_rescan_since=True)

    assert summary["new_games"] == 2
    assert summary["new_user_deviations"] == 1  # g_before excluded by per-repo start date!

    # Resolve the deviation, then sync a newer game repeating the same mistake -> should reopen
    db_path = os.path.join(get_user_dir(), "profiles", "AliceProf.db")
    db = DatabaseManager(db_path, base=UserBase)
    sess = db.get_session()
    try:
        items = sess.query(UserDeviationItem).all()
        assert len(items) == 1
        assert items[0].status == "pending"
        game_deviation_service.set_deviation_status(sess, items[0].id, "resolved")
    finally:
        sess.close()
        db.close()

    with patch("opening_fenix.core.services.game_deviation_service.fetch_lichess_games", return_value=[]), \
         patch("opening_fenix.core.services.game_deviation_service.fetch_chesscom_games", return_value=[g_after2]):
        summary2 = game_deviation_service.sync_online_games_for_profile("AliceProf", settings)

    assert summary2["new_user_deviations"] == 1
    db = DatabaseManager(db_path, base=UserBase)
    sess = db.get_session()
    try:
        items = sess.query(UserDeviationItem).all()
        assert len(items) == 1
        assert items[0].occurrences == 2
        assert items[0].status == "pending"
        assert items[0].last_played_uci == "a2a3"
    finally:
        sess.close()
        db.close()


# ─── 3. SRS Policy Tests ────────────────────────────────────────────────────

def test_apply_game_deviation_srs_modes():
    _seed_repertoire_lines("SrsRepo", "w", [(["e2e4", "e7e5"], 1)])
    rm, tm = _make_training_manager("SrsProf", visible_repos=["SrsRepo"])
    rm.set_active_repertoire("SrsRepo")
    fen = chess.STARTING_FEN
    uci = "e2e4"

    # Seed TrainingData at Box 5
    td = TrainingData(repertoire_name="SrsRepo", fen=fen, move_uci=uci, box=5, streak=4, next_due=datetime.datetime.now() + datetime.timedelta(days=20))
    tm.user_session.add(td)
    tm.user_session.commit()

    # Disabled -> untouched
    tm.set_setting("game_sync_srs_enabled", False)
    assert tm.apply_game_deviation_srs("SrsRepo", fen, uci) is None
    tm.user_session.refresh(td)
    assert td.box == 5

    # move_to_box_2_after_correct
    tm.set_setting("game_sync_srs_enabled", True)
    tm.set_setting("game_sync_srs_mode", "move_to_box_2_after_correct")
    res = tm.apply_game_deviation_srs("SrsRepo", fen, uci)
    assert res["old_box"] == 5 and res["new_box"] == 2
    tm.user_session.refresh(td)
    assert td.box == 2

    # step_down_by (Box 5 -> down 2 -> Box 3; Box 2 -> down 3 -> clamped at Box 1)
    td.box = 5
    tm.user_session.commit()
    tm.set_setting("game_sync_srs_mode", "step_down_by")
    tm.set_setting("game_sync_srs_step_down", 2)
    res = tm.apply_game_deviation_srs("SrsRepo", fen, uci)
    assert res["new_box"] == 3

    td.box = 2
    tm.user_session.commit()
    tm.set_setting("game_sync_srs_step_down", 3)
    res = tm.apply_game_deviation_srs("SrsRepo", fen, uci)
    assert res["new_box"] == 1

    # set_to_box (Box 5 -> Box 3; Box 1 -> stays Box 1, never jumps up)
    td.box = 5
    tm.user_session.commit()
    tm.set_setting("game_sync_srs_mode", "set_to_box")
    tm.set_setting("game_sync_srs_target_box", 3)
    res = tm.apply_game_deviation_srs("SrsRepo", fen, uci)
    assert res["new_box"] == 3

    td.box = 1
    tm.user_session.commit()
    res = tm.apply_game_deviation_srs("SrsRepo", fen, uci)
    assert res["new_box"] == 1

    # Unlearned move (no TrainingData row) -> never learned across all 3 modes
    unlearned_uci = "d2d4"
    for mode in ("move_to_box_2_after_correct", "step_down_by", "set_to_box"):
        tm.set_setting("game_sync_srs_mode", mode)
        assert tm.apply_game_deviation_srs("SrsRepo", fen, unlearned_uci) is None
        row = tm.user_session.query(TrainingData).filter_by(repertoire_name="SrsRepo", move_uci=unlearned_uci).first()
        assert row is None

    tm.close()
    rm.close()


def test_prune_online_game_cache_before_since_dates():
    rm, tm = _make_training_manager("PruneProf", visible_repos=["RepoA", "RepoB"])
    sess = tm.user_session

    old_dt = datetime.datetime(2025, 1, 10, 12, 0, 0)
    new_dt = datetime.datetime(2025, 6, 15, 12, 0, 0)
    g_a_old = ImportedGame(platform="lichess", username="u", external_game_id="a_old", played_at=old_dt, user_color="w", matched_repertoire="RepoA", deviation_type="user")
    g_a_new = ImportedGame(platform="lichess", username="u", external_game_id="a_new", played_at=new_dt, user_color="w", matched_repertoire="RepoA", deviation_type="user")
    g_b_old = ImportedGame(platform="lichess", username="u", external_game_id="b_old", played_at=old_dt, user_color="w", matched_repertoire="RepoB", deviation_type="user")
    g_unm_old = ImportedGame(platform="lichess", username="u", external_game_id="u_old", played_at=old_dt, user_color="w", matched_repertoire=None, deviation_type="unmatched")
    d_a_old = UserDeviationItem(repertoire_name="RepoA", fen="f1", expected_uci="e2e4", expected_san="e4", status="pending", last_seen_at=old_dt)
    d_a_new = UserDeviationItem(repertoire_name="RepoA", fen="f2", expected_uci="d2d4", expected_san="d4", status="pending", last_seen_at=new_dt)
    d_b_old = UserDeviationItem(repertoire_name="RepoB", fen="f3", expected_uci="c2c4", expected_san="c4", status="pending", last_seen_at=old_dt)
    sess.add_all([g_a_old, g_a_new, g_b_old, g_unm_old, d_a_old, d_a_new, d_b_old])
    sess.commit()

    # Override RepoA start date forward to 2025-05-01 while RepoB stays at 2025-01-01
    settings = {
        "game_sync_since_date": "2025-01-01",
        "game_sync_repo_since_dates": {"RepoA": "2025-05-01"},
    }
    res = game_deviation_service.prune_online_game_cache_before_since_dates(sess, ["RepoA", "RepoB"], settings)
    assert res["games_deleted"] == 1
    assert res["deviations_deleted"] == 1

    remaining_games = {g.external_game_id for g in sess.query(ImportedGame).all()}
    assert remaining_games == {"a_new", "b_old", "u_old"}
    remaining_devs = {d.fen for d in sess.query(UserDeviationItem).all()}
    assert remaining_devs == {"f2", "f3"}

    # Move global start date forward to 2025-05-01 -> prunes RepoB old and unmatched old
    settings2 = {"game_sync_since_date": "2025-05-01", "game_sync_repo_since_dates": {}}
    res2 = game_deviation_service.prune_online_game_cache_before_since_dates(sess, ["RepoA", "RepoB"], settings2)
    assert res2["games_deleted"] == 2
    assert res2["deviations_deleted"] == 1
    assert {g.external_game_id for g in sess.query(ImportedGame).all()} == {"a_new"}
    assert {d.fen for d in sess.query(UserDeviationItem).all()} == {"f2"}

    tm.close()
    rm.close()


# ─── 4. Launch Counter & UI Tests ───────────────────────────────────────────

def test_three_launch_prompt_gating():
    rm, tm = _make_training_manager("PromptProf")
    assert tm.increment_profile_session_count() == 1
    assert tm.should_show_game_sync_prompt() is False
    assert tm.increment_profile_session_count() == 2
    assert tm.should_show_game_sync_prompt() is False
    assert tm.increment_profile_session_count() == 3
    assert tm.should_show_game_sync_prompt() is True

    # Dismissing hides permanently
    tm.set_setting("game_sync_prompt_state", "dismissed")
    assert tm.should_show_game_sync_prompt() is False
    tm.close()
    rm.close()

    # Free training never prompts
    rm_f, tm_f = _make_training_manager("Freies Training")
    assert tm_f.increment_profile_session_count() == 0
    assert tm_f.should_show_game_sync_prompt() is False
    tm_f.close()
    rm_f.close()


def test_settings_page_and_game_review_dialog_ui(qtbot):
    from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog
    from opening_fenix.gui.dialogs.game_review_dialog import GameReviewDialog
    from opening_fenix.core.config_service import load_config

    _seed_repertoire_lines("UiRepo", "w", [(["e2e4", "e7e5"], 1)])
    rm, tm = _make_training_manager("UiProf", visible_repos=["UiRepo"])

    from PyQt6.QtWidgets import QWidget
    class _FakeMW(QWidget):
        def __init__(self):
            super().__init__()
            self.profile_name = "UiProf"
            self.training_manager = tm
            self.repertoire_manager = rm
        def refresh_online_games_ui(self):
            pass

    fake_mw = _FakeMW()
    qtbot.addWidget(fake_mw)
    dlg = UnifiedSettingsDialog(parent=fake_mw, initial_section="trainer")
    qtbot.addWidget(dlg)
    dlg.navigate_to_online_games()
    assert dlg.pages.currentWidget() == dlg.page_trainer_online_games

    # Enable, add multiple usernames per platform, verify profile-only persistence
    dlg.chk_og_enabled.setChecked(True)
    dlg.txt_og_lichess_add.setText("Alice, alice_alt")
    dlg._add_og_usernames("lichess")
    dlg.txt_og_chesscom_add.setText("alice_cc")
    dlg._add_og_usernames("chesscom")
    dlg.chk_og_srs_enabled.setChecked(True)
    dlg.combo_og_srs_mode.setCurrentIndex(dlg.combo_og_srs_mode.findData("step_down_by"))
    dlg.spin_og_step_down.setValue(2)

    assert tm.get_setting("game_sync_enabled") is True
    assert tm.get_setting("game_sync_lichess_usernames") == ["Alice", "alice_alt"]
    assert tm.get_setting("game_sync_chesscom_usernames") == ["alice_cc"]
    assert tm.get_setting("game_sync_srs_mode") == "step_down_by"
    assert tm.get_setting("game_sync_srs_step_down") == 2

    # Must NOT leak into global config.json
    global_cfg = load_config()
    assert "game_sync_lichess_usernames" not in global_cfg
    assert "game_sync_chesscom_usernames" not in global_cfg

    # GameReviewDialog has all 3 tabs including Opponent Sidelines placeholder
    review = GameReviewDialog(training_manager=tm, profile_name="UiProf")
    qtbot.addWidget(review)
    assert review.tabs.count() == 3
    assert review.tab_opponent is not None

    tm.close()
    rm.close()


def test_mainwindow_discovery_banner_and_quiz_mode(qtbot):
    from opening_fenix.gui.main_window import MainWindow

    _seed_repertoire_lines("QuizRepo", "w", [(["e2e4", "e7e5", "g1f3", "b8c6", "f1c4"], 1)])
    rm, tm = _make_training_manager("QuizProf", visible_repos=["QuizRepo"])
    # Pre-seed 2 launches so launching MainWindow hits launch #3
    tm.set_setting("profile_session_count", 2)
    tm.set_setting("game_sync_enabled", False)
    tm.set_setting("guide_shown", True)
    tm.close()
    rm.close()

    mw = MainWindow("QuizProf")
    qtbot.addWidget(mw)
    # 3rd launch -> discovery banner visible, pill hidden
    assert mw.training_manager.get_setting("profile_session_count") == 3
    assert mw.online_games_discovery_banner.isHidden() is False
    assert mw.btn_online_games.isHidden() is True

    # Snooze hides banner until next launch (3 + 1 == 4)
    mw._snooze_game_sync_prompt()
    assert mw.online_games_discovery_banner.isHidden() is True
    assert mw.training_manager.get_setting("game_sync_prompt_after_session") == 4

    # Enable + add deviation -> pill shows count
    mw.training_manager.set_setting("game_sync_enabled", True)
    mw.training_manager.set_setting("game_sync_srs_enabled", True)
    mw.training_manager.set_setting("game_sync_srs_mode", "move_to_box_2_after_correct")

    b = chess.Board()
    for u in ["e2e4", "e7e5", "g1f3", "b8c6"]:
        b.push(chess.Move.from_uci(u))
    dev_fen4 = " ".join(b.fen().split()[:4])

    dev_item = UserDeviationItem(
        repertoire_name="QuizRepo",
        fen=dev_fen4,
        expected_uci="f1c4",
        expected_san="Bc4",
        last_played_uci="d2d4",
        last_played_san="d4",
        deviation_ply=5,
        occurrences=1,
        status="pending",
        last_seen_at=datetime.datetime(2026, 12, 20, 12, 0),
    )
    mw.training_manager.user_session.add(dev_item)
    mw.training_manager.user_session.commit()

    mw.refresh_online_games_ui()
    assert mw.btn_online_games.isHidden() is False
    assert "1" in mw.btn_online_games.text()

    # Start quiz & test wrong move (no Leitner penalty!) -> correct move (resolves + Box 2!)
    rows = game_deviation_service.get_pending_user_deviations(mw.training_manager.user_session)
    assert len(rows) == 1
    mw.start_game_deviation_quiz(rows)
    assert mw._game_quiz_active is True
    mw.skip_all_animations()
    assert mw.button_state == "waiting_for_move"

    # Wrong move -> show_solution_prompt, mouse_slip hidden, NO TrainingData penalty row created
    mw.check_user_move(chess.Move.from_uci("d2d4"))
    assert mw.button_state == "show_solution_prompt"
    assert mw.btn_mouse_slip.isHidden() is True
    assert mw.training_manager.user_session.query(TrainingData).count() == 0

    # Correct move -> resolves deviation, does NOT create TrainingData for an unlearned move
    mw.check_user_move(chess.Move.from_uci("f1c4"))
    assert mw.button_state == "correct"
    mw.training_manager.user_session.refresh(dev_item)
    assert dev_item.status == "resolved"
    tds = mw.training_manager.user_session.query(TrainingData).all()
    assert len(tds) == 0

    mw.exit_game_deviation_quiz()
    assert mw._game_quiz_active is False
    mw.close()


def test_sync_detects_setting_changes_and_rescans_from_since_date():
    _seed_repertoire_lines("RescanRepo", "w", [(["e2e4", "e7e5", "g1f3", "b8c6", "f1c4"], 1)])
    rm, tm = _make_training_manager("RescanProf", visible_repos=["RescanRepo"])
    tm.close()
    rm.close()

    g1 = OnlineGameRecord(
        "lichess", "alice", "r1", datetime.datetime(2026, 12, 20, 12, 0), "w",
        opponent_name="Opp1", time_control="blitz", result="loss",
        game_url="https://lichess.org/r1", uci_moves=["e2e4", "e7e5", "g1f3", "b8c6", "d2d4"],
    )
    settings = {
        "game_sync_lichess_usernames": ["alice"],
        "game_sync_lichess_use_token": False,
        "game_sync_chesscom_usernames": [],
        "game_sync_since_date": "2026-12-01",
        "game_sync_time_controls": ["blitz", "rapid"],
    }

    seen_since = []

    def _fake_fetch(**kwargs):
        seen_since.append(kwargs.get("since_dt"))
        return [g1]

    with patch("opening_fenix.core.services.game_deviation_service.fetch_lichess_games", side_effect=_fake_fetch):
        # 1st sync -> initial fingerprint -> fetches from since_date (2026-12-01)
        s1 = game_deviation_service.sync_online_games_for_profile("RescanProf", settings)
        assert s1["settings_changed"] is True
        assert seen_since[-1] == datetime.datetime(2026, 12, 1, 0, 0)

        # 2nd sync with identical settings -> incremental watermark (2026-12-20 12:00)
        s2 = game_deviation_service.sync_online_games_for_profile("RescanProf", settings)
        assert s2["settings_changed"] is False
        assert seen_since[-1] == datetime.datetime(2026, 12, 20, 12, 0)

        # 3rd sync after enabling Bullet -> detects settings change & rescans from since_date!
        settings_updated = dict(settings, game_sync_time_controls=["blitz", "rapid", "bullet"])
        s3 = game_deviation_service.sync_online_games_for_profile("RescanProf", settings_updated)
        assert s3["settings_changed"] is True
        assert seen_since[-1] == datetime.datetime(2026, 12, 1, 0, 0)


def test_fetch_lichess_games_paginates_past_300_cap():
    base_ts = int(datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)

    def _make_game(idx: int, ts_ms: int) -> str:
        return json.dumps({
            "id": f"g{idx:04d}",
            "variant": "standard",
            "perf": "blitz",
            "createdAt": ts_ms,
            "lastMoveAt": ts_ms,
            "winner": "white",
            "players": {
                "white": {"user": {"id": "alice", "name": "Alice"}, "rating": 1800},
                "black": {"user": {"id": "bob", "name": "Bob"}, "rating": 1790},
            },
            "moves": "e4 e5",
        })

    # Page 1: 300 games, newest first
    page1_lines = [_make_game(i, base_ts - i * 1000) for i in range(300)]
    page1_oldest = base_ts - 299 * 1000
    # Page 2: 25 older games
    page2_lines = [_make_game(300 + i, page1_oldest - (i + 1) * 1000) for i in range(25)]

    urls_seen = []
    progress_counts = []

    def _fake_open(req, timeout=45):
        urls_seen.append(req.full_url)
        if "until=" not in req.full_url:
            return _FakeResp(("\n".join(page1_lines) + "\n").encode("utf-8"))
        return _FakeResp(("\n".join(page2_lines) + "\n").encode("utf-8"))

    with patch("opening_fenix.core.services.game_fetch_service.safe_urlopen", side_effect=_fake_open):
        games = game_fetch_service.fetch_lichess_games(
            "Alice",
            since_dt=datetime.datetime(2026, 1, 1, 0, 0),
            progress_callback=progress_counts.append,
        )

    assert len(urls_seen) == 2
    assert f"until={page1_oldest - 1}" in urls_seen[1]
    assert len(games) == 325
    assert progress_counts == [300, 325]


def test_token_username_auto_added_and_sync_handoff(qtbot):
    from opening_fenix.core.config_service import load_config, save_config
    from opening_fenix.gui.dialogs.settings import page_online_games as pog
    from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog
    from PyQt6.QtWidgets import QWidget

    _seed_repertoire_lines("TokRepo", "w", [(["e2e4", "e7e5"], 1)])
    rm, tm = _make_training_manager("TokProf", visible_repos=["TokRepo"])
    tm.set_setting("game_sync_enabled", True)
    tm.set_setting("game_sync_lichess_use_token", True)

    cfg = load_config()
    cfg["lichess_token"] = "lip_test_token_123"
    save_config(cfg)

    bg_calls = []

    class _FakeMW(QWidget):
        def __init__(self):
            super().__init__()
            self.repertoire_manager = rm
            self.training_manager = tm
            self.profile_name = "TokProf"

        def refresh_online_games_ui(self):
            pass

        def _maybe_run_bg_game_sync(self, force=False):
            bg_calls.append(force)

    mw = _FakeMW()
    qtbot.addWidget(mw)

    # Pre-seed cache for a fake global token so opening Online Games page auto-adds it immediately
    pog._TOKEN_USERNAME_CACHE["lip_test_token_123"] = "TokenGrandmaster"
    try:
        dlg = UnifiedSettingsDialog(
            parent=mw,
            initial_page="online_games",
        )
        qtbot.addWidget(dlg)

        # Opening the Online Games page should have auto-added the token username and flagged sync
        assert tm.get_setting("game_sync_lichess_usernames") == ["TokenGrandmaster"]
        assert getattr(dlg, "_og_needs_sync_on_close", False) is True

        # Calling again should not duplicate (case-insensitive)
        assert dlg._apply_resolved_lichess_token_username("tokengrandmaster") is False
        assert tm.get_setting("game_sync_lichess_usernames") == ["TokenGrandmaster"]

        # Manually adding a new Chess.com username also marks sync needed
        dlg._og_needs_sync_on_close = False
        dlg.txt_og_chesscom_add.setText("ChessComHero")
        dlg._add_og_usernames("chesscom")
        assert tm.get_setting("game_sync_chesscom_usernames") == ["ChessComHero"]
        assert dlg._og_needs_sync_on_close is True

        # Removing the token username chip automatically unchecks "use token account"
        dlg._remove_og_username("lichess", "TokenGrandmaster")
        assert tm.get_setting("game_sync_lichess_usernames") == []
        assert tm.get_setting("game_sync_lichess_use_token") is False
        assert dlg.chk_og_use_token.isChecked() is False

        # Closing Settings hands off pending sync to MainWindow with force=True
        dlg.close()
        assert bg_calls == [True]
    finally:
        pog._TOKEN_USERNAME_CACHE.pop("lip_test_token_123", None)
        tm.close()
        rm.close()


def test_deviations_ordered_most_recent_first_including_after_rescan(mock_user_dir):
    """Pending deviations are ordered by played_at descending (newest game = #1), including after rescan."""
    db_path = os.path.join(get_user_dir(), "profiles", "OrderProf.db")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    db = DatabaseManager(db_path, base=UserBase)
    sess = db.get_session()
    try:
        t_morning = datetime.datetime(2026, 12, 29, 10, 0, 0)
        t_evening = datetime.datetime(2026, 12, 29, 19, 0, 0)

        # Two deviations on the same day at different timestamps
        d_morning = UserDeviationItem(
            repertoire_name="TestRepo",
            fen="fen_morning",
            expected_uci="e2e4",
            expected_san="e4",
            last_played_uci="d2d4",
            last_played_san="d4",
            status="pending",
            last_seen_at=t_morning,
        )
        d_evening = UserDeviationItem(
            repertoire_name="TestRepo",
            fen="fen_evening",
            expected_uci="g1f3",
            expected_san="Nf3",
            last_played_uci="b1c3",
            last_played_san="Nc3",
            status="pending",
            last_seen_at=t_evening,
        )
        sess.add_all([d_morning, d_evening])
        sess.commit()

        ordered = game_deviation_service.get_pending_user_deviations(sess)
        assert [r["fen"] for r in ordered] == ["fen_evening", "fen_morning"]

        # Seed two already-cached games for the morning deviation where the newer game is from 20:00
        t_latest = datetime.datetime(2026, 12, 29, 20, 0, 0)
        g_old = OnlineGameRecord(
            platform="lichess",
            username="alice",
            external_game_id="g_old",
            played_at=t_morning,
            user_color="w",
            opponent_name="OppOld",
            time_control="blitz",
            result="loss",
            game_url="https://lichess.org/g_old",
            uci_moves=["e2e4", "e7e5"],
        )
        g_new = OnlineGameRecord(
            platform="lichess",
            username="alice",
            external_game_id="g_new",
            played_at=t_latest,
            user_color="w",
            opponent_name="OppNew",
            time_control="blitz",
            result="loss",
            game_url="https://lichess.org/g_new",
            uci_moves=["e2e4", "e7e5"],
        )
        analysis = game_deviation_service.GameAnalysisResult(
            matched_repertoire="TestRepo",
            deviation_type="user",
            in_book_plies=2,
            deviation_ply=3,
            deviation_fen="fen_morning",
            played_uci="d2d4",
            played_san="d4",
            expected_uci="e2e4",
            expected_san="e4",
        )
        # First insert both games as cached rows without updating the deviation
        sess.add(ImportedGame(
            platform="lichess", username="alice", external_game_id="g_old",
            played_at=t_morning, user_color="w", opponent_name="OppOld",
            time_control="blitz", result="loss", game_url="https://lichess.org/g_old",
            matched_repertoire="TestRepo", deviation_type="user",
        ))
        new_row = ImportedGame(
            platform="lichess", username="alice", external_game_id="g_new",
            played_at=t_latest, user_color="w", opponent_name="OppNew",
            time_control="blitz", result="loss", game_url="https://lichess.org/g_new",
            matched_repertoire="TestRepo", deviation_type="user",
        )
        sess.add(new_row)
        sess.flush()
        d_morning.occurrences = 2
        sess.commit()

        # Re-evaluating cached games oldest-first must update last_seen_at/last_game_id without double-counting
        game_deviation_service._upsert_game_and_deviation(sess, g_old, analysis, re_evaluate_existing=True)
        game_deviation_service._upsert_game_and_deviation(sess, g_new, analysis, re_evaluate_existing=True)
        sess.commit()

        sess.refresh(d_morning)
        assert d_morning.last_seen_at == t_latest
        assert d_morning.last_game_id == new_row.id
        assert d_morning.occurrences == 2

        ordered_after = game_deviation_service.get_pending_user_deviations(sess)
        assert [r["fen"] for r in ordered_after] == ["fen_morning", "fen_evening"]
    finally:
        sess.close()
        db.close()
