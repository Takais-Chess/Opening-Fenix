import logging
from logging.handlers import RotatingFileHandler
from unittest.mock import MagicMock

from opening_fenix.core.services import repertoire_core_service as rcs
from opening_fenix.core.services.repertoire_service import RepertoireManager


def test_get_repertoire_lichess_elos_fast_caches_until_invalidation(mock_user_dir, sample_repertoire, monkeypatch):
    rcs.invalidate_repertoire_meta_cache(sample_repertoire)
    calls = {"count": 0}
    orig_connect = rcs.connect_sqlite_readonly

    def counted_connect(*args, **kwargs):
        calls["count"] += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(rcs, "connect_sqlite_readonly", counted_connect)

    res1 = rcs.get_repertoire_lichess_elos_fast(sample_repertoire)
    res2 = rcs.get_repertoire_lichess_elos_fast(sample_repertoire)
    res3 = rcs.get_repertoire_lichess_elos_fast(sample_repertoire)

    assert res1 == res2 == res3
    assert calls["count"] == 1

    rcs.invalidate_repertoire_meta_cache(sample_repertoire)
    rcs.get_repertoire_lichess_elos_fast(sample_repertoire)
    assert calls["count"] == 2


def test_repertoire_comment_language_cached(mock_user_dir, sample_repertoire):
    mgr = RepertoireManager(profile_name="TestUser")
    try:
        mgr.set_active_repertoire(sample_repertoire)
        assert mgr.get_comment_language("auto") == "auto"
        # Mutate cached sentinel directly to verify second call uses cache rather than DB
        mgr.core._cached_comment_language = "en"
        assert mgr.get_comment_language("auto") == "en"
    finally:
        mgr.close()


def test_training_manager_prio_overlay_guarded(training_manager, monkeypatch):
    calls = {"count": 0}
    orig = training_manager._apply_priority_overlay

    def counted():
        calls["count"] += 1
        return orig()

    monkeypatch.setattr(training_manager, "_apply_priority_overlay", counted)
    training_manager._ensure_forward_cache()
    training_manager._ensure_forward_cache()
    training_manager._ensure_forward_cache()
    assert calls["count"] == 1


def test_variation_entry_point_fen_in_memory_fast_path(training_manager):
    training_manager._ensure_forward_cache()
    pos = next(iter(training_manager._pos_cache.values()))
    pos.variation_1 = "TestVar"
    fen = training_manager.repertoire_manager.get_variation_entry_point_fen(
        "TestVar", training_manager=training_manager
    )
    assert fen == pos.fen


def test_logger_uses_rotating_file_handler():
    from opening_fenix.core.logger import logger

    rotating = [h for h in logger.handlers if isinstance(h, RotatingFileHandler)]
    assert len(rotating) == 1
    assert rotating[0].maxBytes == 2 * 1024 * 1024
    assert logger.level in (logging.INFO, logging.DEBUG)


def test_toggle_learning_mode_does_not_reload_repertoire(qapp, training_manager, monkeypatch):
    from opening_fenix.gui.main_window import MainWindow

    win = MainWindow(profile_name="TestUser")
    try:
        win.repertoire_manager = training_manager.repertoire_manager
        win.training_manager = training_manager

        called = {"change": 0, "preload": 0}
        monkeypatch.setattr(win, "change_repertoire", lambda *a, **kw: called.__setitem__("change", called["change"] + 1))
        monkeypatch.setattr(win, "_schedule_repertoire_preload", lambda *a, **kw: called.__setitem__("preload", called["preload"] + 1))

        win.btn_learn_new.setChecked(True)
        win.toggle_learning_mode()
        assert win.training_mode == "new"
        assert called["change"] == 0
        assert called["preload"] == 1

        win.btn_learn_new.setChecked(False)
        win.toggle_learning_mode()
        assert win.training_mode == "due"
        assert called["change"] == 0
        assert called["preload"] == 2
    finally:
        win.close()
