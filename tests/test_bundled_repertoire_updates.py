import json
import os

import chess
import pytest

from opening_fenix.core.chess_text import get_multilingual_comment_dict
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.meta_utils import set_meta
from opening_fenix.core.db.models import Move, Position, RepertoireLevel, RepertoireMove
from opening_fenix.core.services.bundled_repertoire_update_service import (
    ACTION_KEEP,
    ACTION_MERGE,
    ACTION_REPLACE,
    MergeOptions,
    apply_bundled_repertoire_updates,
    compute_repertoire_diff,
    find_bundled_repertoire_updates,
    merge_repertoire_dbs,
)


def _fen4(board: chess.Board) -> str:
    return " ".join(board.fen().split(" ", 4)[:4])


def _create_sample_repo(
    base_dir: str,
    repo_name: str,
    moves_spec: list,
    levels_spec: list,
    comments_by_fen: dict | None = None,
    vars_by_fen: dict | None = None,
    extra_files: dict | None = None,
) -> tuple[str, str]:
    """
    Helper to create a real SQLite repertoire DB.
    moves_spec: list of (uci_sequence_list, level, nag)
    levels_spec: list of (order, name, target_elo)
    """
    repo_dir = os.path.join(base_dir, "repertoires", repo_name)
    os.makedirs(repo_dir, exist_ok=True)
    db_path = os.path.join(repo_dir, f"{repo_name}.db")
    for p in (db_path, db_path + "-wal", db_path + "-shm"):
        if os.path.exists(p):
            os.remove(p)

    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        set_meta(session, "name", repo_name)
        set_meta(session, "color", "white")

        for order_val, name, elo in levels_spec:
            session.add(RepertoireLevel(order=order_val, name=name, target_elo=elo))

        start_board = chess.Board()
        start_fen = _fen4(start_board)
        pos_map = {}

        def _get_or_create_pos(fen: str) -> Position:
            if fen in pos_map:
                return pos_map[fen]
            comment = (comments_by_fen or {}).get(fen)
            v_tuple = (vars_by_fen or {}).get(fen, (None, None, None))
            p = Position(
                fen=fen,
                comment=comment,
                variation_1=v_tuple[0],
                variation_2=v_tuple[1],
                variation_3=v_tuple[2],
            )
            session.add(p)
            session.flush()
            pos_map[fen] = p
            return p

        _get_or_create_pos(start_fen)

        move_map = {}
        for seq, level, nag in moves_spec:
            b = chess.Board()
            for idx, uci in enumerate(seq):
                from_fen = _fen4(b)
                mv = chess.Move.from_uci(uci)
                san = b.san(mv)
                b.push(mv)
                to_fen = _fen4(b)

                p_from = _get_or_create_pos(from_fen)
                p_to = _get_or_create_pos(to_fen)

                m_key = (p_from.id, uci)
                if m_key not in move_map:
                    m_obj = Move(
                        from_position_id=p_from.id,
                        to_position_id=p_to.id,
                        uci=uci,
                        san=san,
                        nag=nag if idx == len(seq) - 1 else 0,
                    )
                    session.add(m_obj)
                    session.flush()
                    move_map[m_key] = m_obj
                    session.add(RepertoireMove(move_id=m_obj.id, level=level, is_active=True))
                elif idx == len(seq) - 1:
                    move_map[m_key].nag = nag
                    rm = session.query(RepertoireMove).filter_by(move_id=move_map[m_key].id).first()
                    if rm:
                        rm.level = level

        session.commit()
    finally:
        session.close()
        db.engine.dispose()

    for rel_path, content in (extra_files or {}).items():
        full_p = os.path.join(repo_dir, *rel_path.split("/"))
        os.makedirs(os.path.dirname(full_p), exist_ok=True)
        with open(full_p, "w", encoding="utf-8") as f:
            f.write(content)

    return repo_dir, db_path


def _fen_after(ucis: list[str]) -> str:
    b = chess.Board()
    for u in ucis:
        b.push(chess.Move.from_uci(u))
    return _fen4(b)


def test_semantic_diff_detects_moves_levels_comments_and_files(tmp_path):
    user_root = str(tmp_path / "user")
    bundle_root = str(tmp_path / "bundle")

    fen_e4 = _fen_after(["e2e4"])
    fen_e4_e5 = _fen_after(["e2e4", "e7e5"])
    fen_e4_c5 = _fen_after(["e2e4", "c7c5"])

    u_dir, u_db = _create_sample_repo(
        user_root,
        "MyCourse",
        moves_spec=[
            (["e2e4", "e7e5"], 1, 1),
            (["e2e4", "e7e6"], 1, 0),  # User-only move -> appears as removed in bundle
        ],
        levels_spec=[(1, "Basic", 1400)],
        comments_by_fen={
            fen_e4: json.dumps({"de": "Alter Kommentar"}),
        },
        vars_by_fen={fen_e4_e5: ("Open Game", None, None)},
        extra_files={"Model Games.pgn": "old pgn"},
    )

    b_dir, b_db = _create_sample_repo(
        bundle_root,
        "MyCourse",
        moves_spec=[
            (["e2e4", "e7e5"], 2, 3),  # Level changed 1->2, NAG changed 1->3
            (["e2e4", "c7c5"], 2, 0),  # New move in bundle
        ],
        levels_spec=[(1, "Basics Renamed", 1400), (2, "Advanced", 1800)],
        comments_by_fen={
            fen_e4: json.dumps({"de": "Neuer Kommentar", "en": "New English"}),
            fen_e4_c5: json.dumps({"de": "Sizilianisch"}),
        },
        vars_by_fen={fen_e4_e5: ("King's Pawn", None, None)},
        extra_files={"Model Games.pgn": "new pgn", "Tactics/Tactics.pgn": "tactics"},
    )

    diff = compute_repertoire_diff("MyCourse", u_dir, u_db, b_dir, b_db)
    assert diff.has_changes is True
    assert diff.moves_added == 1  # c7c5
    assert diff.moves_removed == 1  # e7e6
    assert diff.move_level_changes == 2  # e2e4 and e7e5 both moved from level 1 -> 2
    assert diff.levels_added == ["Advanced"]
    assert diff.levels_renamed == [("Basic", "Basics Renamed")]
    assert diff.comments_added == 2  # fen_e4 gained 'en', fen_e4_c5 gained 'de'
    assert diff.comments_edited == 1  # fen_e4 'de' edited
    assert diff.variations_changed == 1
    assert diff.nags_changed == 1
    assert diff.extra_files_added == 1
    assert diff.extra_files_modified == 1


def test_find_updates_respects_build_type_and_seen_hashes(tmp_path):
    user_root = str(tmp_path / "user")
    bundle_root = str(tmp_path / "bundle")

    # Private course (changed)
    _create_sample_repo(user_root, "PrivateCourse", [(["e2e4"], 1, 0)], [(1, "L1", 1500)])
    _create_sample_repo(
        bundle_root, "PrivateCourse", [(["e2e4"], 1, 0), (["d2d4"], 1, 0)], [(1, "L1", 1500)]
    )

    # Public example course (changed)
    _create_sample_repo(
        user_root, "Tarrasch Example Course", [(["d2d4"], 1, 0)], [(1, "L1", 1500)]
    )
    _create_sample_repo(
        bundle_root,
        "Tarrasch Example Course",
        [(["d2d4"], 1, 0), (["c2c4"], 1, 0)],
        [(1, "L1", 1500)],
    )

    # Identical private course (should never be listed)
    _create_sample_repo(user_root, "UnchangedCourse", [(["e2e4"], 1, 0)], [(1, "L1", 1500)])
    _create_sample_repo(bundle_root, "UnchangedCourse", [(["e2e4"], 1, 0)], [(1, "L1", 1500)])

    priv_updates = find_bundled_repertoire_updates(
        user_dir=user_root, bundled_sources=[bundle_root], is_public=False
    )
    assert [u.repo_name for u in priv_updates] == ["PrivateCourse"]

    pub_updates = find_bundled_repertoire_updates(
        user_dir=user_root, bundled_sources=[bundle_root], is_public=True
    )
    assert [u.repo_name for u in pub_updates] == ["Tarrasch Example Course"]

    # Keeping the private course records its hash -> no longer prompts
    apply_bundled_repertoire_updates(
        [(priv_updates[0], ACTION_KEEP)], user_dir=user_root, create_backup=False
    )
    priv_updates_after = find_bundled_repertoire_updates(
        user_dir=user_root, bundled_sources=[bundle_root], is_public=False
    )
    assert priv_updates_after == []

    # Updating the bundle again produces a new hash -> prompts again
    _create_sample_repo(
        bundle_root,
        "PrivateCourse",
        [(["e2e4"], 1, 0), (["d2d4"], 1, 0), (["g1f3"], 1, 0)],
        [(1, "L1", 1500)],
    )
    priv_updates_v3 = find_bundled_repertoire_updates(
        user_dir=user_root, bundled_sources=[bundle_root], is_public=False
    )
    assert [u.repo_name for u in priv_updates_v3] == ["PrivateCourse"]


def test_apply_replace_replaces_db_and_extra_files(tmp_path):
    user_root = str(tmp_path / "user")
    bundle_root = str(tmp_path / "bundle")

    u_dir, u_db = _create_sample_repo(
        user_root,
        "CourseA",
        [(["e2e4"], 1, 0)],
        [(1, "L1", 1500)],
        extra_files={"Model Games.pgn": "old"},
    )
    _create_sample_repo(
        bundle_root,
        "CourseA",
        [(["d2d4"], 1, 0)],
        [(1, "L1", 1500)],
        extra_files={"Model Games.pgn": "new"},
    )

    updates = find_bundled_repertoire_updates(
        user_dir=user_root, bundled_sources=[bundle_root], is_public=False
    )
    assert len(updates) == 1

    res = apply_bundled_repertoire_updates(
        [(updates[0], ACTION_REPLACE)], user_dir=user_root, create_backup=False
    )
    assert res["replaced"] == ["CourseA"]
    assert not res["errors"]

    # Verify DB now has d2d4 and NOT e2e4
    db = DatabaseManager(u_db)
    s = db.get_session()
    try:
        ucis = {m.uci for m in s.query(Move).all()}
        assert ucis == {"d2d4"}
    finally:
        s.close()
        db.engine.dispose()

    with open(os.path.join(u_dir, "Model Games.pgn"), "r", encoding="utf-8") as f:
        assert f.read() == "new"


@pytest.mark.parametrize("comment_policy", ["keep_mine", "use_new", "combine"])
def test_merge_repertoire_dbs_policies(tmp_path, comment_policy):
    user_root = str(tmp_path / f"user_{comment_policy}")
    bundle_root = str(tmp_path / f"bundle_{comment_policy}")

    fen_e4 = _fen_after(["e2e4"])

    _, u_db = _create_sample_repo(
        user_root,
        "MergeCourse",
        moves_spec=[
            (["e2e4"], 1, 1),
            (["e2e4", "e7e6"], 1, 0),  # User custom move - MUST be preserved!
        ],
        levels_spec=[(1, "MyLevel", 1400)],
        comments_by_fen={fen_e4: json.dumps({"de": "Meine Notiz"})},
        vars_by_fen={fen_e4: ("Meine Variante", None, None)},
    )

    _, b_db = _create_sample_repo(
        bundle_root,
        "MergeCourse",
        moves_spec=[
            (["e2e4"], 2, 3),  # Level 1->2, NAG 1->3
            (["e2e4", "c7c5"], 2, 0),  # New bundled move - MUST be added!
        ],
        levels_spec=[(1, "BundleL1", 1400), (2, "BundleL2", 1800)],
        comments_by_fen={fen_e4: json.dumps({"de": "Neue Kursnotiz", "en": "English note"})},
        vars_by_fen={fen_e4: ("Neue Variante", None, None)},
    )

    opts = MergeOptions(
        comment_policy=comment_policy,
        level_policy="use_new" if comment_policy == "use_new" else "keep_mine",
        annotation_policy="use_new" if comment_policy == "use_new" else "keep_mine",
    )
    merge_repertoire_dbs(u_db, b_db, options=opts)

    db = DatabaseManager(u_db)
    s = db.get_session()
    try:
        ucis = {m.uci for m in s.query(Move).all()}
        # Additive: both user's e7e6 AND bundled c7c5 exist
        assert {"e2e4", "e7e6", "c7c5"}.issubset(ucis)

        # Level 2 added
        level_orders = {lvl.order for lvl in s.query(RepertoireLevel).all()}
        assert {1, 2}.issubset(level_orders)

        # Check e2e4 level & NAG
        m_e4 = s.query(Move).filter_by(uci="e2e4").first()
        rm_e4 = s.query(RepertoireMove).filter_by(move_id=m_e4.id).first()
        pos_e4 = s.query(Position).filter_by(fen=fen_e4).first()

        c_dict = get_multilingual_comment_dict(pos_e4.comment or "")
        # Missing English language is ALWAYS filled in regardless of policy
        assert c_dict.get("en") == "English note"

        if comment_policy == "keep_mine":
            assert c_dict.get("de") == "Meine Notiz"
            assert rm_e4.level == 1
            assert m_e4.nag == 1
            assert pos_e4.variation_1 == "Meine Variante"
        elif comment_policy == "use_new":
            assert c_dict.get("de") == "Neue Kursnotiz"
            assert rm_e4.level == 2
            assert m_e4.nag == 3
            assert pos_e4.variation_1 == "Neue Variante"
        elif comment_policy == "combine":
            assert "Meine Notiz" in c_dict.get("de", "")
            assert "Neue Kursnotiz" in c_dict.get("de", "")
    finally:
        s.close()
        db.engine.dispose()


def test_bundled_repertoire_update_dialog_ui(qapp, tmp_path):
    from opening_fenix.gui.dialogs.bundled_repertoire_update_dialog import (
        BundledRepertoireUpdateDialog,
    )

    user_root = str(tmp_path / "user")
    bundle_root = str(tmp_path / "bundle")
    _create_sample_repo(user_root, "UiCourse", [(["e2e4"], 1, 0)], [(1, "L1", 1500)])
    _create_sample_repo(
        bundle_root, "UiCourse", [(["e2e4"], 1, 0), (["d2d4"], 1, 0)], [(1, "L1", 1500)]
    )

    updates = find_bundled_repertoire_updates(
        user_dir=user_root, bundled_sources=[bundle_root], is_public=False
    )
    assert len(updates) == 1

    dlg = BundledRepertoireUpdateDialog(updates, user_dir=user_root)
    try:
        # Safe default: Keep current, merge panel hidden
        assert dlg.get_selected_decisions()[0][1] == ACTION_KEEP
        assert dlg.merge_panel.isHidden()

        # Switch to Merge -> merge panel becomes visible
        dlg._set_all_actions(ACTION_MERGE)
        assert dlg.get_selected_decisions()[0][1] == ACTION_MERGE
        assert not dlg.merge_panel.isHidden()

        # Test presets
        dlg._apply_preset_take_updates()
        opts = dlg.get_merge_options()
        assert opts.comment_policy == "use_new"
        assert opts.level_policy == "use_new"
        assert opts.annotation_policy == "use_new"
        assert opts.extra_files_policy == "overwrite"

        dlg._apply_preset_protect_mine()
        opts = dlg.get_merge_options()
        assert opts.comment_policy == "keep_mine"
        assert opts.level_policy == "keep_mine"
        assert opts.annotation_policy == "keep_mine"
        assert opts.extra_files_policy == "add_missing"

        # Apply merge
        dlg._on_apply_clicked()
        assert dlg.apply_results is not None
        assert dlg.apply_results["merged"] == ["UiCourse"]
    finally:
        dlg.close()
