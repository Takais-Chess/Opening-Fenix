import sys
import pytest
from PyQt6.QtWidgets import QApplication
from opening_fenix.gui.dialogs.login_dialog import LoginDialog, RepertoireSelectionDialog
from opening_fenix.creator.repo_selection_dialog import NewRepertoireDialog


def test_login_dialog_taskbar_close_filter(qtbot):
    dlg = LoginDialog()
    qtbot.addWidget(dlg)

    if sys.platform == "win32":
        assert getattr(dlg, "_taskbar_filter", None) is not None

    dlg.reject()
    assert getattr(dlg, "_taskbar_filter", None) is None


def test_login_dialog_taskbar_close_accept(qtbot):
    dlg = LoginDialog()
    qtbot.addWidget(dlg)

    if sys.platform == "win32":
        assert getattr(dlg, "_taskbar_filter", None) is not None

    dlg.accept()
    assert getattr(dlg, "_taskbar_filter", None) is None


def test_repertoire_selection_dialog_taskbar_close_filter(qtbot):
    dlg = RepertoireSelectionDialog()
    qtbot.addWidget(dlg)

    if sys.platform == "win32":
        assert getattr(dlg, "_taskbar_filter", None) is not None

    dlg.reject()
    assert getattr(dlg, "_taskbar_filter", None) is None


def test_new_repertoire_dialog_taskbar_close_filter(qtbot):
    dlg = NewRepertoireDialog()
    qtbot.addWidget(dlg)

    if sys.platform == "win32":
        assert getattr(dlg, "_taskbar_filter", None) is not None

    dlg.reject()
    assert getattr(dlg, "_taskbar_filter", None) is None


def test_login_dialog_loading_state_suppresses_auto_create_profile(qtbot, mock_user_dir, monkeypatch):
    dlg = LoginDialog()
    qtbot.addWidget(dlg)
    asked = []
    monkeypatch.setattr(dlg, "_ask_profile_name", lambda: asked.append(True) or ("", False))

    try:
        dlg.show()
        dlg.show_loading_state("User1")
        QApplication.processEvents()
        assert asked == []

        dlg.create_new_profile()
        assert asked == []
    finally:
        dlg.reject()


def test_taskbar_close_filter_auto_uninstalls_on_gc_and_destroy(qapp):
    if sys.platform != "win32":
        pytest.skip("Windows-only native event filter")

    import gc
    from PyQt6 import sip
    from opening_fenix.gui.native_close_filter import (
        _ACTIVE_NATIVE_FILTERS,
        uninstall_taskbar_close_filter,
    )

    dlg = LoginDialog()
    flt = dlg._taskbar_filter
    assert flt is not None
    assert flt in _ACTIVE_NATIVE_FILTERS

    del dlg
    gc.collect()
    qapp.processEvents()

    assert flt._uninstalled is True
    assert flt not in _ACTIVE_NATIVE_FILTERS
    uninstall_taskbar_close_filter(flt)

    dlg2 = LoginDialog()
    flt2 = dlg2._taskbar_filter
    assert flt2 is not None
    assert flt2 in _ACTIVE_NATIVE_FILTERS

    sip.delete(dlg2)
    qapp.processEvents()
    assert flt2._uninstalled is True
    assert flt2 not in _ACTIVE_NATIVE_FILTERS
