from unittest.mock import MagicMock, patch
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox

from opening_fenix.core.translation import translator
from opening_fenix.gui.dialogs.course_import_dialog import get_category_badge_info
from opening_fenix.core.services.course_import_service import CATEGORY_MODEL, CATEGORY_INTRO
from opening_fenix.gui.dialogs.login_dialog import RepertoireSelectionDialog
from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog
from opening_fenix.gui.widgets.tour_overlay import GuidedTourOverlay


def test_tour_overlay_back_button_navigation(qtbot):
    from PyQt6.QtWidgets import QWidget

    parent = QWidget()
    parent.setFixedSize(800, 600)
    qtbot.addWidget(parent)
    parent.show()

    tour = GuidedTourOverlay(parent)
    tour.add_step(None, "Step 1", "First")
    tour.add_step(None, "Step 2", "Second")
    tour.add_step(None, "Step 3", "Third")

    tour.start_tour()
    assert tour.current_step == 0
    assert not tour.btn_back.isVisible()

    qtbot.mouseClick(tour.btn_next, Qt.MouseButton.LeftButton)
    assert tour.current_step == 1
    assert tour.btn_back.isVisible()

    qtbot.mouseClick(tour.btn_next, Qt.MouseButton.LeftButton)
    assert tour.current_step == 2
    assert tour.btn_back.isVisible()

    qtbot.mouseClick(tour.btn_back, Qt.MouseButton.LeftButton)
    assert tour.current_step == 1
    qtbot.mouseClick(tour.btn_back, Qt.MouseButton.LeftButton)
    assert tour.current_step == 0
    assert not tour.btn_back.isVisible()

    tour.hide()
    tour._detach_event_filter()


def test_repertoire_selection_confirm_disabled_until_checked(qapp, mock_user_dir, sample_repertoire):
    dlg = RepertoireSelectionDialog()
    dlg.show()
    try:
        assert len(dlg.repo_buttons) >= 1
        assert not dlg.btn_ok.isEnabled()
        assert dlg.lbl_selection_hint.isVisible()

        dlg.repo_buttons[0].setChecked(True)
        assert dlg.btn_ok.isEnabled()
        assert not dlg.lbl_selection_hint.isVisible()

        dlg.repo_buttons[0].setChecked(False)
        assert not dlg.btn_ok.isEnabled()
        assert dlg.lbl_selection_hint.isVisible()
    finally:
        dlg.close()


def test_settings_search_finds_lazy_page_settings(qapp, mock_user_dir):
    dlg = UnifiedSettingsDialog(parent=None, initial_section="trainer")
    try:
        queries_to_pages = {
            "Leitner": dlg.page_trainer_behavior,
            "Stockfish": dlg.page_engine,
            "Audio": dlg.page_general,
            "Arrow": dlg.page_appearance,
            "Spellcheck": dlg.page_cr_workspace,
            "Backup": dlg.page_cr_backups,
            "Prio": dlg.page_cr_tools,
            "Cloud": dlg.page_storage,
        }
        for q, expected_page in queries_to_pages.items():
            dlg.filter_sidebar_tree(q)
            visible_pages = []
            root = dlg.sidebar_tree.invisibleRootItem()
            for i in range(root.childCount()):
                sec = root.child(i)
                for j in range(sec.childCount()):
                    child = sec.child(j)
                    if not child.isHidden():
                        pw = dlg._get_page_widget_by_index(child.data(0, Qt.ItemDataRole.UserRole))
                        visible_pages.append(pw)
            assert expected_page in visible_pages, f"Query '{q}' did not match expected page"
    finally:
        dlg.close()


def test_mass_prune_and_prio_leveling_require_confirmation(qapp, mock_user_dir, sample_repertoire, monkeypatch):
    from opening_fenix.creator.creator_window import CreatorBackend

    backend = CreatorBackend()
    backend.load_repertoire(sample_repertoire)
    dlg = UnifiedSettingsDialog(parent=None, backend=backend, initial_section="creator")
    try:
        dlg._ensure_page_built(dlg.page_cr_tools)

        # 1. Mass prune: No cancels, Yes applies
        with patch.object(backend, "get_low_popularity_prune_impact", return_value=(3, 1)), \
             patch.object(backend, "apply_low_popularity_prune", return_value=3) as mock_prune, \
             patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.No):
            dlg._apply_low_popularity_prune()
            mock_prune.assert_not_called()

        with patch.object(backend, "get_low_popularity_prune_impact", return_value=(3, 1)), \
             patch.object(backend, "apply_low_popularity_prune", return_value=3) as mock_prune, \
             patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Yes):
            dlg._apply_low_popularity_prune()
            mock_prune.assert_called_once()

        # 2. Priority leveling: No cancels, Yes applies
        if dlg.combo_prio_target.count() == 0:
            dlg.combo_prio_target.addItem("Level 1", 1)
        with patch.object(backend, "get_priority_level_impact", return_value=4), \
             patch.object(backend, "apply_priority_level_update", return_value=4) as mock_prio, \
             patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            dlg._apply_prio_level_adjustment()
            mock_prio.assert_not_called()

        with patch.object(backend, "get_priority_level_impact", return_value=4), \
             patch.object(backend, "apply_priority_level_update", return_value=4) as mock_prio, \
             patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dlg._apply_prio_level_adjustment()
            mock_prio.assert_called_once()
    finally:
        dlg.close()
        backend.close()


def test_cloud_force_sync_requires_confirmation(qapp, mock_user_dir):
    dlg = UnifiedSettingsDialog(parent=None, initial_section="trainer")
    try:
        with patch("opening_fenix.core.services.cloud_sync_service.CloudSyncService.force_push_item") as mock_push, \
             patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.No):
            dlg._force_sync_item("push", "repertoire", "MyRepo")
            mock_push.assert_not_called()

        with patch("opening_fenix.core.services.cloud_sync_service.CloudSyncService.force_push_item", return_value=(True, "OK")) as mock_push, \
             patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Yes), \
             patch.object(dlg, "_refresh_cloud_storage_ui"), \
             patch.object(dlg, "populate_active_repo_dropdown"), \
             patch.object(dlg, "refresh_trainer_repertoire_cards"):
            dlg._force_sync_item("push", "repertoire", "MyRepo")
            mock_push.assert_called_once_with("repertoire", "MyRepo")
    finally:
        dlg.close()


def test_english_localization_fixes():
    translator.load_language("en")
    try:
        _, model_lbl = get_category_badge_info(CATEGORY_MODEL)
        _, intro_lbl = get_category_badge_info(CATEGORY_INTRO)
        assert model_lbl == "Model"
        assert intro_lbl == "Intro"
    finally:
        translator.load_language("de")
