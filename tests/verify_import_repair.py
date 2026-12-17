import os
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import Move, RepertoireMove
from opening_fenix.core.services.import_service import import_pgn_to_db
from opening_fenix.core.utils import get_repertoire_db_path


def test_import_no_holes(mock_user_dir, tmp_path):
    repo_name = "Test_Import_Repair"
    db_path = get_repertoire_db_path(repo_name)

    pgn_text = """[Event "Test"]
[Site "?"]
[Date "????.??.??"]
[Round "?"]
[White "Player"]
[Black "Opponent"]
[Result "*"]

1. e4 e5 2. Nf3 Nc6 3. Bb5 *
"""
    pgn_file = tmp_path / "test_import.pgn"
    pgn_file.write_text(pgn_text, encoding="utf-8")

    success, msg = import_pgn_to_db(str(pgn_file), repo_name, "w", "Grundlagen", 1)
    assert success, f"Import failed: {msg}"

    db = DatabaseManager(db_path)
    try:
        session = db.get_session()
        try:
            count = session.query(RepertoireMove).count()
            assert count == 5

            subq = session.query(Move.from_position_id).join(
                RepertoireMove, Move.id == RepertoireMove.move_id
            ).distinct().subquery()
            gaps = (
                session.query(Move)
                .outerjoin(RepertoireMove, Move.id == RepertoireMove.move_id)
                .filter(RepertoireMove.id == None)  # noqa: E711
                .filter(Move.to_position_id.in_(subq))
                .all()
            )
            assert len(gaps) == 0
        finally:
            session.close()
    finally:
        db.close()
