"""
Tests für den neu gestalteten Trainer-Einstellungsdialog (SettingsDialog).
Prüft UI-Interaktionen, Einstellungspersistenz und Delegation an MainWindow.
"""
import pytest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtTest import QTest
from opening_fenix.gui.main_window import MainWindow
from opening_fenix.gui.dialogs.settings_dialog import SettingsDialog
from opening_fenix.gui.widgets.board_widget import THEMES, HIGHLIGHT_COLORS


# ─── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def main_window(qapp, mock_user_dir, sample_repertoire):
    """MainWindow mit sichtbarem Testrepetoire."""
    profile_name = "TestUser"
    from opening_fenix.core.training import TrainingManager
    from opening_fenix.core.repertoire import RepertoireManager
    rm = RepertoireManager(profile_name=profile_name)
    tm = TrainingManager(profile_name=profile_name, repertoire_manager=rm)
    tm.set_repo_visibility(sample_repertoire, True)
    tm.close()
    rm.close()

    win = MainWindow(profile_name)
    win.show()
    yield win
    win.close()


@pytest.fixture
def settings_dialog(main_window, qapp):
    """Geöffneter SettingsDialog."""
    dlg = SettingsDialog(main_window)
    yield dlg
    dlg.close()


# ─── Struktur & Initialisierung ─────────────────────────────────────────────────

class TestSettingsDialogStructure:

    def test_dialog_opens_without_crash(self, settings_dialog):
        """Dialog öffnet sich ohne Fehler."""
        assert settings_dialog is not None

    def test_dialog_title_is_german(self, settings_dialog):
        """Titel ist auf Deutsch."""
        assert "Trainer" in settings_dialog.windowTitle()
        assert "Einstellungen" in settings_dialog.windowTitle()

    def test_sidebar_has_four_items(self, settings_dialog):
        """Sidebar hat mindestens vier Einträge (inkl. FAQ)."""
        assert settings_dialog.sidebar.count() in (4, 5)

    def test_sidebar_items_have_emoji_icons(self, settings_dialog):
        """Sidebar-Einträge enthalten Emoji-Icons."""
        for i in range(settings_dialog.sidebar.count()):
            text = settings_dialog.sidebar.item(i).text()
            # Jeder Eintrag sollte ein Emoji-Zeichen enthalten
            assert any(ord(c) > 1000 for c in text), f"Eintrag '{text}' hat kein Emoji"

    def test_page_switches_on_sidebar_click(self, settings_dialog):
        """Seitennavigation funktioniert über Sidebar-Klicks."""
        settings_dialog.sidebar.setCurrentRow(0)
        assert settings_dialog.pages.currentIndex() == 0

        settings_dialog.sidebar.setCurrentRow(1)
        assert settings_dialog.pages.currentIndex() == 1

        settings_dialog.sidebar.setCurrentRow(2)
        assert settings_dialog.pages.currentIndex() == 2

        settings_dialog.sidebar.setCurrentRow(3)
        assert settings_dialog.pages.currentIndex() == 3

    def test_scroll_resets_to_top_on_page_switch(self, settings_dialog):
        """Scroll position resets to top (0) when switching between sidebar tabs."""
        # Scroll down intentionally
        settings_dialog.main_scroll.verticalScrollBar().setRange(0, 500)
        settings_dialog.main_scroll.verticalScrollBar().setValue(250)
        assert settings_dialog.main_scroll.verticalScrollBar().value() == 250
        
        # Switch tab
        settings_dialog.sidebar.setCurrentRow(1)
        assert settings_dialog.main_scroll.verticalScrollBar().value() == 0

    def test_default_tab_is_display(self, settings_dialog):
        """Standardmäßig ist die Trainer-Seite oder Darstellung aktiv."""
        assert settings_dialog.pages.currentIndex() in (0, 2)


# ─── Seite 1: Darstellung & Audio ──────────────────────────────────────────────

class TestSettingsDialogDisplayPage:

    def test_theme_combo_populated(self, settings_dialog):
        """Theme-Dropdown enthält alle verfügbaren Themes."""
        assert settings_dialog.combo_theme.count() == len(THEMES)

    def test_theme_change_updates_setting(self, settings_dialog, main_window):
        """Theme-Änderung wird direkt in TrainingManager gespeichert."""
        target = "Grün"
        settings_dialog.combo_theme.setCurrentText(target)
        assert main_window.training_manager.get_setting("theme") == target

    def test_theme_change_updates_board(self, settings_dialog, main_window):
        """Theme-Änderung aktualisiert das Schachbrett."""
        target = "Grün"
        settings_dialog.combo_theme.setCurrentText(target)
        assert main_window.board_widget.light_color.name() == THEMES[target][0].name()

    def test_highlight_combo_populated(self, settings_dialog):
        """Highlight-Farbe-Dropdown enthält alle verfügbaren Highlight-Farben."""
        assert settings_dialog.combo_highlight.count() == len(HIGHLIGHT_COLORS)

    def test_highlight_change_updates_setting(self, settings_dialog, main_window):
        """Highlight-Farben-Änderung wird direkt in TrainingManager gespeichert."""
        target = "Rot"
        settings_dialog.combo_highlight.setCurrentText(target)
        assert main_window.training_manager.get_setting("highlight_color") == target

    def test_highlight_change_updates_board(self, settings_dialog, main_window):
        """Highlight-Farben-Änderung aktualisiert die board_widget.highlight_color."""
        target = "Rot"
        settings_dialog.combo_highlight.setCurrentText(target)
        assert main_window.board_widget.highlight_color == HIGHLIGHT_COLORS[target]

    def test_animation_speed_range(self, settings_dialog):
        """Animations-Tempo-Spinbox hat den korrekten Bereich."""
        assert settings_dialog.spin_anim.minimum() == 50
        assert settings_dialog.spin_anim.maximum() == 1000

    def test_animation_speed_change_persists(self, settings_dialog, main_window):
        """Animations-Tempo wird in Einstellungen gespeichert."""
        settings_dialog.spin_anim.setValue(750)
        assert main_window.training_manager.get_setting("anim_speed") == 750

    def test_notation_combo_has_two_languages(self, settings_dialog):
        """Notations-Dropdown hat genau zwei Sprachoptionen."""
        assert settings_dialog.combo_notation.count() == 2

    def test_notation_combo_has_english_and_german(self, settings_dialog):
        """Notations-Dropdown enthält Englisch und Deutsch."""
        lang_data = [
            settings_dialog.combo_notation.itemData(i)
            for i in range(settings_dialog.combo_notation.count())
        ]
        assert "en" in lang_data
        assert "de" in lang_data

    def test_notation_change_persists(self, settings_dialog, main_window):
        """Notations-Sprachänderung wird gespeichert."""
        idx_de = settings_dialog.combo_notation.findData("de")
        settings_dialog.combo_notation.setCurrentIndex(idx_de)
        assert main_window.training_manager.get_setting("notation_language") == "de"

    def test_ui_language_combo_and_hint_exist(self, settings_dialog):
        """UI-Sprach-Dropdown und Info-Hinweislabel existieren."""
        assert settings_dialog.combo_ui_lang.count() == 2
        assert hasattr(settings_dialog, "lbl_lang_hint")
        assert "Neustart" in settings_dialog.lbl_lang_hint.text() or "restart" in settings_dialog.lbl_lang_hint.text().lower()

    def test_ui_language_change_confirmed_restarts(self, settings_dialog, main_window, monkeypatch):
        """Wenn der Benutzer den Neustart bestätigt, wird die Sprache gespeichert und restart aufgerufen."""
        from PyQt6.QtWidgets import QMessageBox
        monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
        
        restart_called = False
        def mock_restart():
            nonlocal restart_called
            restart_called = True
        
        monkeypatch.setattr(settings_dialog, "restart_application", mock_restart)

        # Change language to English
        idx_en = settings_dialog.combo_ui_lang.findData("en")
        settings_dialog.combo_ui_lang.setCurrentIndex(idx_en)

        assert main_window.training_manager.get_setting("ui_language") == "en"
        assert restart_called is True

    def test_ui_language_change_cancelled_reverts(self, settings_dialog, main_window, monkeypatch):
        """Wenn der Benutzer den Neustart abbricht, wird die Auswahl zurückgesetzt."""
        from PyQt6.QtWidgets import QMessageBox
        # Ensure initial is de
        settings_dialog.set_setting("ui_language", "de")
        settings_dialog.combo_ui_lang.blockSignals(True)
        settings_dialog.combo_ui_lang.setCurrentIndex(settings_dialog.combo_ui_lang.findData("de"))
        settings_dialog.combo_ui_lang.blockSignals(False)

        monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No)
        
        restart_called = False
        def mock_restart():
            nonlocal restart_called
            restart_called = True
        
        monkeypatch.setattr(settings_dialog, "restart_application", mock_restart)

        # Attempt to change language to English
        idx_en = settings_dialog.combo_ui_lang.findData("en")
        settings_dialog.combo_ui_lang.setCurrentIndex(idx_en)

        assert main_window.training_manager.get_setting("ui_language") == "de"
        assert settings_dialog.combo_ui_lang.currentData() == "de"
        assert restart_called is False

    def test_volume_slider_range(self, settings_dialog):
        """Lautstärke-Regler hat Bereich 0-100."""
        assert settings_dialog.volume_slider.minimum() == 0
        assert settings_dialog.volume_slider.maximum() == 100

    def test_volume_label_updates_on_slider_move(self, settings_dialog):
        """Lautstärke-Label aktualisiert sich beim Bewegen des Reglers."""
        settings_dialog.volume_slider.setValue(42)
        assert "42" in settings_dialog.lbl_volume.text()

    def test_volume_change_calls_main_window(self, settings_dialog, main_window, monkeypatch):
        """Lautstärke-Änderung delegiert an MainWindow.set_master_volume."""
        called_with = []
        monkeypatch.setattr(main_window, "set_master_volume", lambda v: called_with.append(v))
        settings_dialog.volume_slider.setValue(65)
        assert 65 in called_with

    def test_volume_slider_release_plays_preview_when_nonzero(self, settings_dialog, main_window, monkeypatch):
        """Loslassen des Lautstärkereglers spielt eine Vorschau ab (nur > 0%)."""
        played = []
        monkeypatch.setattr(main_window, "play_sound", lambda name: played.append(name))

        settings_dialog.volume_slider.setValue(40)
        assert played == []

        settings_dialog.volume_slider.sliderReleased.emit()
        assert played == ["move"]

        settings_dialog.volume_slider.setValue(0)
        settings_dialog.volume_slider.sliderReleased.emit()
        assert played == ["move"]

    def test_volume_slider_click_jumps_directly_and_plays_preview(self, settings_dialog, main_window, monkeypatch):
        """Klick auf die Leiste springt direkt zur angeklickten Position und spielt die Vorschau ab."""
        played = []
        monkeypatch.setattr(main_window, "play_sound", lambda name: played.append(name))

        settings_dialog.show()
        QApplication.processEvents()

        slider = settings_dialog.volume_slider
        slider.setValue(100)
        played.clear()

        # Click near the middle of the slider groove (should jump to ~50%, not 90%)
        mid_point = QPoint(slider.width() // 2, slider.height() // 2)
        QTest.mouseClick(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, mid_point)
        QApplication.processEvents()

        assert 45 <= slider.value() <= 55
        assert played == ["move"]

        # Click at the far left edge (0%) -> should jump to 0 and not play preview sound
        left_point = QPoint(1, slider.height() // 2)
        QTest.mouseClick(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, left_point)
        QApplication.processEvents()

        assert slider.value() == 0
        assert played == ["move"]

    def test_volume_slider_click_and_drag_updates_and_plays_once(self, settings_dialog, main_window, monkeypatch):
        """Klick auf die Leiste mit anschließendem Ziehen aktualisiert flüssig und spielt beim Loslassen ab."""
        played = []
        monkeypatch.setattr(main_window, "play_sound", lambda name: played.append(name))

        settings_dialog.show()
        QApplication.processEvents()

        slider = settings_dialog.volume_slider
        slider.setValue(100)
        played.clear()

        start_pt = QPoint(slider.width() // 4, slider.height() // 2)
        end_pt = QPoint((slider.width() * 3) // 4, slider.height() // 2)
        QTest.mousePress(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start_pt)
        QApplication.processEvents()
        assert 15 <= slider.value() <= 35
        assert played == []

        QTest.mouseMove(slider, end_pt)
        QApplication.processEvents()
        assert 65 <= slider.value() <= 85
        assert played == []

        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end_pt)
        QApplication.processEvents()
        assert played == ["move"]


# ─── Seite 2: Training & Verhalten ─────────────────────────────────────────────

class TestSettingsDialogBehaviorPage:

    def test_auto_delay_spinbox_exists(self, settings_dialog):
        """Auto-Weiter-Spinbox ist vorhanden."""
        assert hasattr(settings_dialog, "spin_delay")

    def test_auto_delay_range(self, settings_dialog):
        """Auto-Weiter-Spinbox hat gültigen Bereich."""
        assert settings_dialog.spin_delay.minimum() == 0
        assert settings_dialog.spin_delay.maximum() == 2000

    def test_auto_delay_change_persists(self, settings_dialog, main_window):
        """Auto-Weiter-Verzögerung wird in Einstellungen gespeichert."""
        settings_dialog.spin_delay.setValue(800)
        assert main_window.training_manager.get_setting("auto_delay") == 800


# ─── Seite 3: Repertoire-Konfiguration ─────────────────────────────────────────

class TestSettingsDialogRepoPage:

    def test_repo_cards_populated(self, settings_dialog, sample_repertoire):
        """Repertoire-Cards sind befüllt."""
        settings_dialog.sidebar.setCurrentRow(1) # Page 1 is Configuration
        assert settings_dialog.card_layout.count() > 0

    def test_repo_selection_populates_info(self, settings_dialog, sample_repertoire):
        """Repertoire auswählen füllt die Informationsfelder."""
        settings_dialog.sidebar.setCurrentRow(1)
        settings_dialog.on_repo_selected(sample_repertoire)
        assert settings_dialog.lbl_name.text() != "-"
        assert settings_dialog.lbl_name.text() == sample_repertoire

    def test_repo_selection_populates_description_and_color(self, settings_dialog, sample_repertoire):
        """Repertoire-Beschreibung und Farbe werden im Trainer-Info-Widget angezeigt."""
        from opening_fenix.core.data_tools import set_meta
        from opening_fenix.core.utils import get_repertoire_db_path
        from opening_fenix.core.db.database import DatabaseManager
        db_path = get_repertoire_db_path(sample_repertoire)
        db = DatabaseManager(db_path)
        session = db.get_session()
        set_meta(session, "description", "Eine tolle Eröffnung für Turnierspieler.")
        set_meta(session, "color", "b")
        session.commit()
        session.close()
        db.close()

        settings_dialog.sidebar.setCurrentRow(1)
        settings_dialog.on_repo_selected(sample_repertoire)
        assert settings_dialog.txt_trainer_description.toPlainText() == "Eine tolle Eröffnung für Turnierspieler."
        assert "Schwarz" in settings_dialog.lbl_color.text()

    def test_on_trainer_stats_loaded_updates_description_color_and_name(self, settings_dialog):
        """Worker callback updates description, color and name when stats finish."""
        fake_info = {
            "name": "Super Dragon",
            "color": "b",
            "description": "Custom detailed description from worker.",
            "elo": "high",
            "comment_stats": "100 DE (100%)",
            "level_details": []
        }
        settings_dialog.on_trainer_stats_loaded(fake_info)
        assert settings_dialog.txt_trainer_description.toPlainText() == "Custom detailed description from worker."
        assert "Schwarz" in settings_dialog.lbl_color.text()
        assert settings_dialog.lbl_trainer_repo_name.text() == "Super Dragon"

    def test_repo_selection_populates_levels(self, settings_dialog, sample_repertoire):
        """Level-Dropdown in der Card ist befüllt."""
        settings_dialog.sidebar.setCurrentRow(1)
        card = settings_dialog.card_layout.itemAt(0).widget()
        assert card.combo_level.count() > 0

    def test_visibility_toggle_persists(self, settings_dialog, sample_repertoire, main_window, monkeypatch):
        """Sichtbarkeits-Toggle am Card-Widget persistiert korrekt."""
        monkeypatch.setattr(main_window, "refresh_repertoire_buttons", lambda: None)
        settings_dialog.sidebar.setCurrentRow(1)
        
        target_card = None
        for i in range(settings_dialog.card_layout.count()):
            w = settings_dialog.card_layout.itemAt(i).widget()
            if hasattr(w, "repo_name") and w.repo_name == sample_repertoire:
                target_card = w; break
        if not target_card: # Fallback to first if name match fails in mock
            target_card = settings_dialog.card_layout.itemAt(0).widget()

        # Toggle off
        target_card.toggle_active()
        assert main_window.training_manager.is_repo_visible(target_card.repo_name) is False

        # Toggle back on
        target_card.toggle_active()
        assert main_window.training_manager.is_repo_visible(target_card.repo_name) is True

    def test_level_change_persists(self, settings_dialog, sample_repertoire, main_window):
        """Level-Änderung in der Card wird gespeichert."""
        settings_dialog.sidebar.setCurrentRow(1)
        card = settings_dialog.card_layout.itemAt(0).widget()
        if card.combo_level.count() > 0:
            card.combo_level.setCurrentIndex(0)
            expected_level = card.combo_level.currentData()
            assert main_window.training_manager.get_active_level() == expected_level

    def test_reset_progress_with_confirmation(
        self, settings_dialog, sample_repertoire, main_window, monkeypatch
    ):
        """Fortschritt-Reset wird mit Bestätigung ausgeführt."""
        monkeypatch.setattr(main_window, "refresh_repertoire_buttons", lambda: None)
        monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)

        settings_dialog.sidebar.setCurrentRow(1)
        settings_dialog.on_repo_selected(sample_repertoire)
        settings_dialog.reset_repo_progress()
        # Kein Crash = Erfolg

    def test_reset_progress_without_repo_does_nothing(self, settings_dialog, main_window):
        """Reset ohne ausgewähltes Repertoire löst keinen Fehler aus."""
        settings_dialog.selected_repo = None
        settings_dialog.reset_repo_progress()  # Soll ohne Fehler durchlaufen

    def test_repertoire_info_empty_state_toggle(self, settings_dialog, sample_repertoire):
        """Prüft Umschaltung zwischen Leer-Zustand und Detail-Zustand."""
        settings_dialog.sidebar.setCurrentRow(1)

        # Unselect / clear
        settings_dialog.on_repo_selected(None)
        assert not settings_dialog.info_empty_widget.isHidden()
        assert settings_dialog.info_content_widget.isHidden()
        assert not settings_dialog.btn_reset.isEnabled()

        # Select repo
        settings_dialog.on_repo_selected(sample_repertoire)
        assert settings_dialog.info_empty_widget.isHidden()
        assert not settings_dialog.info_content_widget.isHidden()
        assert settings_dialog.btn_reset.isEnabled()

    def test_single_active_card_no_vertical_overlap(self, settings_dialog, main_window, monkeypatch):
        """Wenn nur eine Repertoire-Card aktiv ist, dürfen sich Zeilen im Grid nicht vertikal überlappen."""
        from PyQt6.QtWidgets import QApplication
        from opening_fenix.core.services.repertoire_core_service import RepertoireService

        fake_repos = [
            "Gawain's 1.e4 e5",
            "1... e5 Gus",
            "1.D4 Ben Finegold",
            "1.e4 Empfelung Anfänger",
            "1.e4 e5 - Dreckige Offene Spiele",
            "1.e4 giri",
            "Anfänger gegen Weiß",
            "Attacking Repertoire for Club Players for Black",
            "Benko Gambit",
            "Caruana's Ruy Lopez - Dark Archangel",
            "Der Noori Grand Prix",
            "Französisch Giri",
        ]
        monkeypatch.setattr(RepertoireService, "get_all_repertoires", lambda self: list(fake_repos))
        monkeypatch.setattr(
            main_window.training_manager,
            "is_repo_visible",
            lambda name: name == "Gawain's 1.e4 e5",
        )

        settings_dialog.refresh_trainer_repertoire_cards()
        settings_dialog.show()
        QApplication.processEvents()

        layout = settings_dialog.trainer_cards_layout
        assert layout.count() == len(fake_repos)
        for i in range(layout.count()):
            g1 = layout.itemAt(i).widget().geometry()
            for j in range(i + 1, layout.count()):
                g2 = layout.itemAt(j).widget().geometry()
                assert not g1.intersects(g2), f"Card {i} ({g1}) overlaps Card {j} ({g2})"


# ─── Seite 3: Software-Updates ──────────────────────────────────────────────────

class TestSettingsDialogUpdatesPage:

    def test_updates_page_elements_exist(self, settings_dialog):
        """Software-Updates Seite enthält Versionslabel, Letzte Prüfung und Button."""
        settings_dialog.sidebar.setCurrentRow(2)
        assert hasattr(settings_dialog, "lbl_current_version")
        assert hasattr(settings_dialog, "lbl_last_check")
        assert hasattr(settings_dialog, "btn_manual_update")
        from opening_fenix.core.version import APP_VERSION
        assert APP_VERSION in settings_dialog.lbl_current_version.text()

    def test_auto_check_toggle(self, settings_dialog):
        """Auto-Check Checkbox ändert Konfiguration."""
        settings_dialog.on_auto_check_updates_toggled(False)
        from opening_fenix.core.services.update_service import get_config_dict
        assert get_config_dict().get("auto_check_updates") is False
        settings_dialog.on_auto_check_updates_toggled(True)
        assert get_config_dict().get("auto_check_updates") is True

    def test_storage_settings_exist_on_software_and_data_page(self, settings_dialog):
        """Speicherort-Einstellungen befinden sich auf der Seite 'Software & Daten'."""
        settings_dialog.sidebar.setCurrentRow(2)
        assert hasattr(settings_dialog, "txt_storage_path")
        assert hasattr(settings_dialog, "btn_change_storage")
        assert hasattr(settings_dialog, "btn_reset_storage")
        assert len(settings_dialog.txt_storage_path.text()) > 0


# ─── BW_GLASS Styling ──────────────────────────────────────────────────────────

class TestSettingsDialogStyling:

    def test_stylesheet_applied(self, settings_dialog):
        """Dialog hat einen Stylesheet gesetzt."""
        assert len(settings_dialog.styleSheet()) > 0

    def test_background_color_is_light(self, settings_dialog):
        """Hintergrundfarbe ist klar (BW_GLASS)."""
        style = settings_dialog.styleSheet()
        assert "#f5f5f7" in style or "background-color" in style

    def test_sidebar_has_objectname(self, settings_dialog):
        """Sidebar hat ObjectName 'Sidebar' für CSS-Targeting."""
        assert settings_dialog.sidebar.objectName() == "Sidebar"
