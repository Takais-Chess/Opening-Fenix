import pytest
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QApplication

from opening_fenix.gui.styles import (
    COLORS,
    DARK_COLORS,
    LIGHT_COLORS,
    get_bw_glass_style,
    get_main_window_style,
    get_tooltip_style,
    is_dark_mode,
    set_dark_mode,
    setup_app_palette,
    setup_light_palette,
)


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture(autouse=True)
def _restore_light_mode(qapp):
    """Always leave the process in standard Light Mode after each test."""
    yield
    setup_light_palette(qapp)


def test_set_dark_mode_updates_colors_in_place():
    assert not is_dark_mode()
    assert COLORS["beige"] == LIGHT_COLORS["beige"]

    set_dark_mode(True)
    assert is_dark_mode()
    assert COLORS["beige"] == DARK_COLORS["beige"]
    assert COLORS["brown_text"] == DARK_COLORS["brown_text"]

    set_dark_mode(False)
    assert not is_dark_mode()
    assert COLORS["beige"] == LIGHT_COLORS["beige"]


def test_setup_app_palette_and_stylesheets_reflect_theme(qapp):
    setup_app_palette(qapp, dark_mode=True)
    assert is_dark_mode()
    assert qapp.palette().color(QPalette.ColorRole.Window).name() == "#181a1f"
    assert "#262b35" in get_tooltip_style()
    assert "Experimental Dark Mode Overrides" in get_bw_glass_style()
    assert "#111318" in get_main_window_style()

    setup_light_palette(qapp)
    assert not is_dark_mode()
    assert qapp.palette().color(QPalette.ColorRole.Window).red() == 240
    assert "Experimental Dark Mode Overrides" not in get_bw_glass_style()
    assert "#d1bfae" in get_main_window_style()


def test_unified_settings_dark_mode_toggle_and_badge(qapp, tmp_path, monkeypatch):
    import json
    from PyQt6.QtWidgets import QMessageBox
    from opening_fenix.core import data_tools
    from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog

    monkeypatch.setattr(data_tools, "get_user_dir", lambda: str(tmp_path))

    dlg = UnifiedSettingsDialog(None)
    restarts = []
    monkeypatch.setattr(dlg, "restart_application", lambda: restarts.append(True))
    try:
        dlg.init_page_appearance(dlg.page_appearance)
        assert hasattr(dlg, "chk_dark_mode")
        assert hasattr(dlg, "lbl_dark_mode_badge")
        badge_txt = dlg.lbl_dark_mode_badge.text().lower()
        assert "experiment" in badge_txt
        assert not dlg.chk_dark_mode.isChecked()

        # Declining restart reverts the checkbox and leaves config untouched
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.No)
        dlg.chk_dark_mode.setChecked(True)
        qapp.processEvents()
        assert not dlg.chk_dark_mode.isChecked()
        assert restarts == []
        assert not (tmp_path / "config.json").exists()

        # Confirming restart persists dark_mode=True and triggers restart
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Yes)
        dlg.chk_dark_mode.setChecked(True)
        qapp.processEvents()
        assert dlg.chk_dark_mode.isChecked()
        assert dlg.get_setting("dark_mode", False) is True
        assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["dark_mode"] is True
        assert restarts == [True]

        # Confirming restart again persists dark_mode=False and triggers restart
        dlg.chk_dark_mode.setChecked(False)
        qapp.processEvents()
        assert not dlg.chk_dark_mode.isChecked()
        assert dlg.get_setting("dark_mode", True) is False
        assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["dark_mode"] is False
        assert restarts == [True, True]
    finally:
        dlg.close()


def test_transform_qss_for_dark_mode_preserves_accents_and_is_idempotent():
    from opening_fenix.gui.styles import transform_qss_for_dark_mode

    light_qss = """
    QDialog { background-color: #f8fafc; }
    QFrame#Card { background-color: #ffffff; border: 1px solid #e2e8f0; }
    QLabel { color: #0f172a; }
    QPushButton#Accent { background-color: #7c3aed; color: #ffffff; }
    """
    dark_qss = transform_qss_for_dark_mode(light_qss)
    assert "/* __fenix_dark__ */" in dark_qss
    assert "background-color: #181a1f" in dark_qss
    assert "background-color: #22262e" in dark_qss
    assert "border: 1px solid #353b48" in dark_qss
    assert "color: #e5e7eb" in dark_qss
    # Colored button accent and white foreground text MUST stay intact
    assert "background-color: #7c3aed" in dark_qss
    assert "color: #ffffff" in dark_qss
    # Idempotent
    assert transform_qss_for_dark_mode(dark_qss) == dark_qss


def test_live_roundtrip_on_task_center_dialog(qapp):
    from opening_fenix.gui.dialogs.task_center_dialog import TaskCenterDialog
    from opening_fenix.gui.styles import reapply_theme_to_open_windows

    dlg = TaskCenterDialog(None, active_repo_name=None)
    try:
        orig_ss = dlg.styleSheet()
        assert "#f8fafc" in orig_ss

        reapply_theme_to_open_windows(True)
        qapp.processEvents()
        dark_ss = dlg.styleSheet()
        assert "/* __fenix_dark__ */" in dark_ss
        assert "#181a1f" in dark_ss

        reapply_theme_to_open_windows(False)
        qapp.processEvents()
        assert dlg.styleSheet() == orig_ss
    finally:
        dlg.close()


def test_preserve_theme_colors_widget_is_skipped(qapp):
    from PyQt6.QtWidgets import QPushButton
    from opening_fenix.gui.styles import apply_dark_mode_to_widget

    btn = QPushButton("Swatch")
    btn.setProperty("preserve_theme_colors", True)
    orig_ss = "QPushButton { background-color: #ffffff; color: #000000; }"
    btn.setStyleSheet(orig_ss)

    apply_dark_mode_to_widget(btn, True)
    assert btn.styleSheet() == orig_ss


def test_qmenu_and_qdialog_dark_global_stylesheet(qapp):
    from PyQt6.QtWidgets import QDialog, QMenu
    from opening_fenix.gui.styles import setup_app_palette

    setup_app_palette(qapp, dark_mode=True)
    app_ss = qapp.styleSheet()
    assert "QMenu {" in app_ss
    assert "QDialog, QMessageBox" in app_ss

    menu = QMenu()
    menu.addAction("Test")
    dlg = QDialog()
    assert qapp.palette().color(QPalette.ColorRole.Window).name() == "#181a1f"
    menu.deleteLater()
    dlg.deleteLater()


def test_dark_mode_chevron_svgs_and_qss_swap():
    import os
    from opening_fenix.gui.styles import (
        get_chevron_icon_path,
        get_chevron_up_icon_path,
        transform_qss_for_dark_mode,
    )

    assert get_chevron_icon_path().endswith("chevron_down.svg")
    assert get_chevron_up_icon_path().endswith("chevron_up.svg")

    set_dark_mode(True)
    down_dark = get_chevron_icon_path()
    up_dark = get_chevron_up_icon_path()
    assert down_dark.endswith("chevron_down_dark.svg")
    assert up_dark.endswith("chevron_up_dark.svg")
    assert os.path.exists(down_dark)
    assert os.path.exists(up_dark)

    qss = f'QComboBox::down-arrow {{ image: url("chevron_down.svg"); }} QSpinBox::up-arrow {{ image: url("chevron_up.svg"); }}'
    dark_qss = transform_qss_for_dark_mode(qss)
    assert "chevron_down_dark.svg" in dark_qss
    assert "chevron_up_dark.svg" in dark_qss


def test_html_inline_color_remapping_and_qlabel_roundtrip(qapp):
    from PyQt6.QtWidgets import QLabel
    from opening_fenix.gui.styles import (
        apply_dark_mode_to_widget,
        transform_html_colors_for_dark_mode,
    )

    raw_html = '<span style="color: #3e2723;">Hello</span> <b style="color: #166534;">OK</b>'
    dark_html = transform_html_colors_for_dark_mode(raw_html)
    assert "#e5e7eb" in dark_html
    assert "#86efac" in dark_html

    lbl = QLabel(raw_html)
    apply_dark_mode_to_widget(lbl, True)
    assert "#e5e7eb" in lbl.text()
    apply_dark_mode_to_widget(lbl, False)
    assert lbl.text() == raw_html


def test_get_audit_icon_renders_in_dark_mode(qapp):
    from opening_fenix.gui.styles import get_audit_icon

    set_dark_mode(True)
    icon = get_audit_icon("search", 16, "#5d4037")
    assert not icon.isNull()


def test_luminance_fallback_and_theme_adapted_icons(qapp):
    import os
    from opening_fenix.core.utils import get_base_path
    from opening_fenix.gui.styles import get_theme_adapted_icon, transform_qss_for_dark_mode

    qss = (
        "QFrame { background-color: #f4f1ea; border: 1px solid #d8d5cf; }"
        " QLabel { color: #222222; }"
        " QPushButton { background-color: #2563eb; color: #ffffff; }"
    )
    dark_qss = transform_qss_for_dark_mode(qss)
    assert "background-color: #22262e" in dark_qss
    assert "border: 1px solid #353b48" in dark_qss
    assert "color: #e5e7eb" in dark_qss
    # Saturated accent and white text untouched
    assert "background-color: #2563eb" in dark_qss
    assert "color: #ffffff" in dark_qss

    for rel in ("assets/Icons/lichess.png", "assets/Icons/decision_tree.svg"):
        path = os.path.join(get_base_path(), *rel.split("/"))
        assert os.path.exists(path)
        set_dark_mode(False)
        assert not get_theme_adapted_icon(path, 20).isNull()
        set_dark_mode(True)
        assert not get_theme_adapted_icon(path, 20).isNull()


def test_separate_dark_design_defaults_and_isolation(qapp, tmp_path, monkeypatch):
    from opening_fenix.core import data_tools
    from opening_fenix.core.services import update_service
    from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog
    from opening_fenix.gui.styles import (
        DARK_MODE_DESIGN_DEFAULTS,
        get_effective_design_setting,
        is_separate_dark_design_active,
    )

    cfg_store = {
        "theme": "Braun (Klassisch)",
        "creator_move_arrow_color": "#143C96",
    }
    monkeypatch.setattr(data_tools, "get_user_dir", lambda: str(tmp_path))
    monkeypatch.setattr(update_service, "get_config_dict", lambda: cfg_store)
    monkeypatch.setattr(update_service, "save_config_dict", lambda c: cfg_store.update(c))

    # 1. Default is separate design ON; in Light Mode values stay untouched
    set_dark_mode(False)
    assert not is_separate_dark_design_active(cfg_store)
    assert get_effective_design_setting("theme", "Braun (Klassisch)", cfg_store) == "Braun (Klassisch)"

    # 2. In Dark Mode, curated defaults kick in automatically
    set_dark_mode(True)
    assert is_separate_dark_design_active(cfg_store)
    assert get_effective_design_setting("theme", "Braun (Klassisch)", cfg_store) == "Schiefer"
    assert get_effective_design_setting("creator_move_arrow_color", "#143C96", cfg_store) == "#38BDF8"

    # 3. UnifiedSettingsDialog writes dark tweaks into dark_mode_design without overwriting Light Mode
    dlg = UnifiedSettingsDialog(None)
    try:
        dlg.get_config = lambda: cfg_store
        dlg.profile_settings = {"theme": "Braun (Klassisch)", "creator_move_arrow_color": "#143C96"}
        dlg.init_page_appearance(dlg.page_appearance)
        assert dlg.chk_dark_separate_design.isChecked()

        dlg.set_setting("theme", "Walnuss")
        dlg.set_setting("creator_move_arrow_color", "#F97316")
        assert cfg_store["theme"] == "Braun (Klassisch)"
        assert cfg_store["creator_move_arrow_color"] == "#143C96"
        assert cfg_store["dark_mode_design"]["theme"] == "Walnuss"
        assert cfg_store["dark_mode_design"]["creator_move_arrow_color"] == "#F97316"
        assert dlg.get_setting("theme") == "Walnuss"
        assert dlg.get_light_setting("theme") == "Braun (Klassisch)"

        # 4. Turning separate design OFF falls back to Light Mode without deleting dark_mode_design
        dlg.chk_dark_separate_design.setChecked(False)
        qapp.processEvents()
        assert cfg_store["dark_mode_separate_design"] is False
        assert dlg.get_setting("theme") == "Braun (Klassisch)"
        assert cfg_store["dark_mode_design"]["theme"] == "Walnuss"

        # Turning back ON restores saved dark customizations
        dlg.chk_dark_separate_design.setChecked(True)
        qapp.processEvents()
        assert dlg.get_setting("theme") == "Walnuss"

        # 5. Copy from Light Mode copies underlying light values into dark_mode_design
        dlg.on_dark_copy_from_light()
        assert cfg_store["dark_mode_design"]["theme"] == "Braun (Klassisch)"
        assert dlg.get_setting("theme") == "Braun (Klassisch)"

        # 6. Reset Dark defaults restores DARK_MODE_DESIGN_DEFAULTS
        dlg.on_dark_reset_defaults()
        assert cfg_store["dark_mode_design"] == DARK_MODE_DESIGN_DEFAULTS
        assert dlg.get_setting("theme") == "Schiefer"
        assert dlg.get_setting("creator_move_arrow_color") == "#38BDF8"
    finally:
        dlg.close()


def test_warm_rgba_banner_remap_and_icon_size(qapp):
    import os
    from opening_fenix.core.utils import get_base_path
    from opening_fenix.gui.scaling import scale
    from opening_fenix.gui.styles import get_theme_adapted_icon, transform_qss_for_dark_mode

    banner_qss = "QFrame#OnlineGamesDiscoveryBanner { background-color: rgba(255, 250, 240, 235); }"
    dark_qss = transform_qss_for_dark_mode(banner_qss)
    assert "rgba(34, 38, 46, 0.92)" in dark_qss

    set_dark_mode(True)
    for rel, sz in (("assets/Icons/lichess.png", 26), ("assets/Icons/decision_tree.svg", 18)):
        path = os.path.join(get_base_path(), *rel.split("/"))
        icon = get_theme_adapted_icon(path, sz)
        px_expected = max(16, scale(sz))
        pix = icon.pixmap(px_expected, px_expected)
        assert not pix.isNull()
        assert pix.deviceIndependentSize().width() == px_expected
        assert pix.deviceIndependentSize().height() == px_expected


def test_splitter_handle_is_transparent_in_dark_mode(qapp):
    from opening_fenix.gui.styles import get_dark_global_stylesheet

    dark_global = get_dark_global_stylesheet()
    assert "QSplitter::handle {" in dark_global
    handle_block = dark_global.split("QSplitter::handle {", 1)[1].split("}", 1)[0]
    assert "background-color: transparent" in handle_block
    assert "#353b48" not in handle_block

    setup_app_palette(qapp, dark_mode=True)
    main_ss = get_main_window_style()
    assert "QSplitter::handle {" in main_ss
    main_handle_block = main_ss.split("QSplitter::handle {", 1)[1].split("}", 1)[0]
    assert "background-color: transparent" in main_handle_block


def test_dark_mode_text_hex_mappings_and_export_disabled_combobox(qapp):
    from opening_fenix.gui.styles import (
        get_export_dialog_style,
        transform_html_colors_for_dark_mode,
        transform_qss_for_dark_mode,
    )

    qss = "QLabel { color: #065f46; } QPushButton { color: #c93b2b; } QTextBrowser { color: #1f2328; }"
    dark_qss = transform_qss_for_dark_mode(qss)
    assert "#6ee7b7" in dark_qss
    assert "#fca5a5" in dark_qss
    assert "#e5e7eb" in dark_qss

    html = '<p style="color: #1f2328;">Release notes</p><span style="color: #065f46;">OK</span>'
    dark_html = transform_html_colors_for_dark_mode(html)
    assert "#e5e7eb" in dark_html
    assert "#6ee7b7" in dark_html

    set_dark_mode(True)
    export_ss = get_export_dialog_style()
    disabled_block = export_ss.split("QComboBox:disabled {", 1)[1].split("}", 1)[0]
    assert "#6b7280" in disabled_block
    assert "rgba(62, 39, 35, 0.45)" not in disabled_block


def test_update_dialogs_render_dark_changelog_html(qapp):
    from opening_fenix.gui.dialogs.stockfish_update_dialog import StockfishUpdateDialog
    from opening_fenix.gui.dialogs.update_dialog import UpdateDialog

    setup_app_palette(qapp, dark_mode=True)
    release = {"tag_name": "v9.9.9", "body": "### Highlights\n- Dark changelog test"}

    d1 = UpdateDialog(release)
    d2 = StockfishUpdateDialog(release)
    try:
        for dlg in (d1, d2):
            ss = dlg.txt_notes.styleSheet()
            assert "#1e222a" in ss
            assert "background-color: #ffffff" not in ss
            html = dlg.txt_notes.toHtml().lower()
            assert "#ffffff" not in html
            assert "#1e222a" in html
            assert "#e5e7eb" in html
    finally:
        d1.close()
        d2.close()


def test_custom_painted_widgets_render_in_light_and_dark_mode(qapp):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QPixmap

    from opening_fenix.creator.tabs.analysis_database_panel import SectionDividerSplitter
    from opening_fenix.gui.dialogs.stats_dialog import BoxDistributionBar
    from opening_fenix.gui.widgets.controls import ToggleSwitch

    for dark in (False, True):
        set_dark_mode(dark)

        sw = ToggleSwitch()
        sw.resize(44, 24)
        pm = QPixmap(sw.size())
        sw.render(pm)
        assert not pm.isNull()
        sw.setChecked(True)
        sw.render(pm)
        sw.deleteLater()

        bar = BoxDistributionBar()
        bar.resize(160, 16)
        pm_bar = QPixmap(bar.size())
        bar.render(pm_bar)  # empty state
        bar.update_distribution({1: 2, 3: 5}, unlearned=4, total_trainable=11)
        bar.render(pm_bar)  # populated + unlearned state
        assert not pm_bar.isNull()
        bar.deleteLater()

        splitter = SectionDividerSplitter(Qt.Orientation.Vertical)
        handle = splitter.createHandle()
        handle.resize(200, 14)
        pm_h = QPixmap(handle.size())
        handle.render(pm_h)
        assert not pm_h.isNull()
        handle.deleteLater()
        splitter.deleteLater()


def test_dark_mode_contrast_fixes_keep_light_mode_unchanged(qapp):
    from opening_fenix.gui.styles import (
        get_bw_glass_style,
        get_indicator_style,
        get_scrollbar_style,
        transform_qss_for_dark_mode,
    )

    # Green semantic banner colors remap in Dark Mode
    dark_banner = transform_qss_for_dark_mode("QLabel { color: #2f5b29; } QLabel#est { color: #2e7d32; }")
    assert "#86efac" in dark_banner
    assert "#2f5b29" not in dark_banner
    assert "#2e7d32" not in dark_banner

    # Light Mode output stays unchanged
    set_dark_mode(False)
    light_sb = get_scrollbar_style()
    light_ind = get_indicator_style()
    light_glass = get_bw_glass_style()
    assert "rgba(15, 23, 42, 0.28)" in light_sb
    assert "QRadioButton::indicator" not in light_ind
    assert "background: #cc6f33;" not in light_glass

    # Dark Mode provides readable scrollbar, radio indicator, and slider styles
    set_dark_mode(True)
    dark_sb = get_scrollbar_style()
    dark_ind = get_indicator_style()
    dark_glass = get_bw_glass_style()
    assert "rgba(226, 232, 240, 0.30)" in dark_sb
    assert "QRadioButton::indicator" in dark_ind
    assert "QRadioButton::indicator:checked" in dark_ind
    assert "background: #cc6f33;" in dark_glass
    assert "background: #f1f5f9;" in dark_glass
