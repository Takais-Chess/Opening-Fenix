import json
import os
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QPoint, QRect, QSize, Qt
from PyQt6.QtGui import QScreen

from opening_fenix.gui import display_utils
from opening_fenix.gui.scaling import scaler


class _FakeScreen:
    """Lightweight stand-in for QScreen in multi-monitor unit tests."""

    def __init__(self, name: str, geom: QRect, avail: QRect | None = None):
        self._name = name
        self._geom = geom
        self._avail = avail or QRect(geom.x(), geom.y(), geom.width(), geom.height() - 40)

    def name(self) -> str:
        return self._name

    def geometry(self) -> QRect:
        return self._geom

    def availableGeometry(self) -> QRect:
        return self._avail


@pytest.fixture
def two_screens():
    primary = _FakeScreen("\\\\.\\DISPLAY1", QRect(0, 0, 1920, 1080))
    secondary = _FakeScreen("\\\\.\\DISPLAY2", QRect(1920, 0, 2560, 1440))
    return primary, secondary


@pytest.fixture(autouse=True)
def reset_scaler_state():
    prev_target = getattr(scaler, "_target_screen", None)
    scaler.reset_emulation()
    scaler.set_target_screen(None)
    yield
    scaler.reset_emulation()
    scaler.set_target_screen(prev_target)


def test_resolve_prefers_explicit_connected_screen(two_screens, mock_user_dir, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    monkeypatch.setattr(display_utils, "_get_connected_screens", lambda: [primary, secondary])
    monkeypatch.setattr(display_utils.QGuiApplication, "primaryScreen", staticmethod(lambda: primary))

    resolved = display_utils.resolve_target_screen(preferred_screen=secondary)
    assert resolved is secondary


def test_resolve_uses_saved_display_by_name(two_screens, mock_user_dir, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    monkeypatch.setattr(display_utils, "_get_connected_screens", lambda: [primary, secondary])
    monkeypatch.setattr(display_utils.QGuiApplication, "primaryScreen", staticmethod(lambda: primary))
    monkeypatch.setattr(display_utils.QApplication, "screenAt", staticmethod(lambda _pt: primary))

    config_path = os.path.join(mock_user_dir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "last_display": {
                    "name": "\\\\.\\DISPLAY2",
                    "geometry": [1920, 0, 2560, 1440],
                }
            },
            f,
        )

    resolved = display_utils.resolve_target_screen()
    assert resolved is secondary


def test_resolve_matches_saved_display_by_geometry_center_when_renamed(two_screens, mock_user_dir, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    monkeypatch.setattr(display_utils, "_get_connected_screens", lambda: [primary, secondary])
    monkeypatch.setattr(display_utils.QGuiApplication, "primaryScreen", staticmethod(lambda: primary))
    monkeypatch.setattr(display_utils.QApplication, "screenAt", staticmethod(lambda _pt: primary))

    config_path = os.path.join(mock_user_dir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "last_display": {
                    "name": "\\\\.\\OLD_NAME",
                    "geometry": [1920, 0, 2560, 1440],
                }
            },
            f,
        )

    resolved = display_utils.resolve_target_screen()
    assert resolved is secondary


def test_resolve_falls_back_to_cursor_screen_when_saved_monitor_disconnected(two_screens, mock_user_dir, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    monkeypatch.setattr(display_utils, "_get_connected_screens", lambda: [primary, secondary])
    monkeypatch.setattr(display_utils.QGuiApplication, "primaryScreen", staticmethod(lambda: primary))
    monkeypatch.setattr(display_utils.QApplication, "screenAt", staticmethod(lambda _pt: secondary))

    # Saved monitor was a third display that is now unplugged
    config_path = os.path.join(mock_user_dir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "last_display": {
                    "name": "\\\\.\\DISPLAY3",
                    "geometry": [5000, 0, 1920, 1080],
                }
            },
            f,
        )

    resolved = display_utils.resolve_target_screen()
    assert resolved is secondary


def test_resolve_falls_back_to_primary_when_cursor_screen_unavailable(two_screens, mock_user_dir, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    monkeypatch.setattr(display_utils, "_get_connected_screens", lambda: [primary, secondary])
    monkeypatch.setattr(display_utils.QGuiApplication, "primaryScreen", staticmethod(lambda: primary))
    monkeypatch.setattr(display_utils.QApplication, "screenAt", staticmethod(lambda _pt: None))

    resolved = display_utils.resolve_target_screen()
    assert resolved is primary


def test_save_last_display_persists_without_clobbering_other_config_keys(qtbot, mock_user_dir, monkeypatch):
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)

    config_path = os.path.join(mock_user_dir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump({"ui_language": "en", "auto_login_profile": "Felix"}, f)

    real_screen = display_utils.QGuiApplication.primaryScreen()
    assert real_screen is not None

    saved = display_utils.save_last_display(real_screen)
    assert saved is True

    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert data["ui_language"] == "en"
    assert data["auto_login_profile"] == "Felix"
    assert "last_display" in data
    assert data["last_display"]["name"] == (real_screen.name() or "")
    assert len(data["last_display"]["geometry"]) == 4


def test_save_last_display_skips_offscreen_test_widget(qtbot, mock_user_dir, monkeypatch):
    from PyQt6.QtWidgets import QWidget

    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    w = QWidget()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    qtbot.addWidget(w)

    assert display_utils.save_last_display(w) is False
    assert not os.path.exists(os.path.join(mock_user_dir, "config.json"))


def test_center_dialog_and_position_window_on_secondary_screen(two_screens, mock_user_dir, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(display_utils, "get_user_dir", lambda: mock_user_dir)
    monkeypatch.setattr(display_utils, "_get_connected_screens", lambda: [primary, secondary])

    mock_dialog = MagicMock()
    mock_dialog.size.return_value = QSize(600, 400)
    mock_dialog.sizeHint.return_value = QSize(600, 400)

    target = display_utils.center_dialog_on_screen(mock_dialog, screen=secondary)
    assert target is secondary
    # secondary availableGeometry: (1920, 0, 2560, 1400) -> centered (600x400) at (2900, 500)
    mock_dialog.move.assert_called_once_with(1920 + (2560 - 600) // 2, 0 + (1400 - 400) // 2)

    mock_window = MagicMock()
    target_w = display_utils.position_window_on_screen(mock_window, screen=secondary)
    assert target_w is secondary
    mock_window.setGeometry.assert_called_once_with(secondary.availableGeometry())


def test_scaler_uses_target_screen_when_set(two_screens, monkeypatch):
    primary, secondary = two_screens
    monkeypatch.setattr(
        "opening_fenix.gui.scaling.QGuiApplication.screens",
        staticmethod(lambda: [primary, secondary]),
    )
    monkeypatch.setattr(
        "opening_fenix.gui.scaling.QGuiApplication.primaryScreen",
        staticmethod(lambda: primary),
    )

    scaler.set_target_screen(primary)
    primary_avail = scaler.get_available_geometry()
    primary_factor = scaler.factor

    scaler.set_target_screen(secondary)
    secondary_avail = scaler.get_available_geometry()
    secondary_factor = scaler.factor

    assert primary_avail == (1920, 1040)
    assert secondary_avail == (2560, 1400)
    assert secondary_factor > primary_factor


def test_title_bar_hands_off_drag_to_system_move(qtbot, monkeypatch):
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QMainWindow
    from opening_fenix.gui.widgets.title_bar import CustomTitleBar

    win = QMainWindow()
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    bar = CustomTitleBar(parent=win)
    win.setMenuWidget(bar)
    win.resize(1000, 700)
    qtbot.addWidget(win)

    called = []
    monkeypatch.setattr(
        "opening_fenix.gui.widgets.title_bar.start_window_system_move",
        lambda w: (called.append(w), True)[1],
    )

    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(200, 15),
        QPointF(500, 100),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.mousePressEvent(press)
    assert bar.is_dragging is True

    # Small move below threshold should not trigger system move yet (preserves double-click)
    small_move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(201, 15),
        QPointF(501, 100),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.mouseMoveEvent(small_move)
    assert called == []

    # Real drag hands off to OS-native system move
    drag_move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(230, 15),
        QPointF(530, 100),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.mouseMoveEvent(drag_move)
    assert called == [win]
    assert bar.is_dragging is False


def test_login_dialog_has_close_button_and_supports_dragging(qtbot, mock_user_dir, monkeypatch):
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent
    from opening_fenix.gui.dialogs.login_dialog import LoginDialog

    monkeypatch.setattr("opening_fenix.gui.dialogs.login_dialog.get_user_dir", lambda: mock_user_dir)
    dlg = LoginDialog()
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    qtbot.addWidget(dlg)

    assert hasattr(dlg, "btn_close")
    assert dlg.btn_close.text() == "✕"

    # Verify dragging hands off to start_window_system_move
    called = []
    monkeypatch.setattr(
        "opening_fenix.gui.dialogs.login_dialog.start_window_system_move",
        lambda w: (called.append(w), True)[1],
    )
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(100, 15),
        QPointF(300, 120),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dlg.mousePressEvent(press)
    drag = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(140, 15),
        QPointF(340, 120),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dlg.mouseMoveEvent(drag)
    assert called == [dlg]

    # Verify clicking close button rejects the dialog
    rejected = []
    dlg.rejected.connect(lambda: rejected.append(True))
    dlg.btn_close.click()
    assert rejected == [True]

