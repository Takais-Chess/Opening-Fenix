from opening_fenix.core.services.repertoire_service import RepertoireManager


def test_bulk_move(mock_user_dir, sample_repertoire):
    """Verify move_all_to_level updates all active moves in an isolated test repertoire."""
    manager = RepertoireManager()
    try:
        repos = manager.get_all_repertoires()
        assert sample_repertoire in repos

        manager.set_active_repertoire(sample_repertoire)
        moves = manager.core.get_all_active_repertoire_moves()
        assert len(moves) > 0

        target_level = 2
        count = manager.move_all_to_level(target_level)
        assert count == len(moves)

        updated_moves = manager.core.get_all_active_repertoire_moves()
        assert all(m.level == target_level for m in updated_moves)
    finally:
        manager.close()
