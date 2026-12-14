"""
Multi-monitor display resolution, placement, and persistence helpers.

Startup display priority:
1. Explicit preferred screen (e.g. parent/previous window's monitor), if still connected.
2. Last-used display saved in local config.json (matched by screen name, then geometry center),
   if still connected.
3. Display currently under the mouse cursor (QApplication.screenAt(QCursor.pos())).
4. Primary display (QGuiApplication.primaryScreen()).
"""

import json
import os
from typing import Any, Dict, Optional

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QCursor, QGuiApplication, QScreen
from PyQt6.QtWidgets import QApplication, QWidget

from opening_fenix.core.logger import logger
from opening_fenix.core.utils import get_user_dir

LAST_DISPLAY_CONFIG_KEY = "last_display"


def _get_connected_screens() -> list:
    """Returns currently connected QScreen instances safely."""
    try:
        screens = QGuiApplication.screens()
        return list(screens) if screens else []
    except Exception:
        return []


def _is_screen_connected(screen: Optional[QScreen]) -> bool:
    """Returns True if the given screen is currently among connected displays."""
    if screen is None:
        return False
    screens = _get_connected_screens()
    if not screens:
        return True
    if screen in screens:
        return True
    try:
        target_name = screen.name()
        if target_name:
            return any(s.name() == target_name for s in screens)
    except Exception:
        pass
    return False


def get_widget_screen(widget: Optional[QWidget]) -> Optional[QScreen]:
    """Safely extracts the QScreen a widget currently resides on."""
    if widget is None:
        return None
    try:
        if hasattr(widget, "screen"):
            scr = widget.screen()
            if isinstance(scr, QScreen):
                return scr
    except Exception:
        pass
    try:
        handle = widget.windowHandle() if hasattr(widget, "windowHandle") else None
        if handle is not None:
            scr = handle.screen()
            if isinstance(scr, QScreen):
                return scr
    except Exception:
        pass
    try:
        if hasattr(widget, "geometry"):
            geom = widget.geometry()
            if hasattr(geom, "center"):
                scr = QApplication.screenAt(geom.center())
                if isinstance(scr, QScreen):
                    return scr
    except Exception:
        pass
    return None


def load_last_display_info() -> Optional[Dict[str, Any]]:
    """Loads the saved last_display dict from local config.json, or None."""
    try:
        config_path = os.path.join(get_user_dir(), "config.json")
        if not os.path.exists(config_path):
            return None
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        info = data.get(LAST_DISPLAY_CONFIG_KEY)
        if isinstance(info, dict):
            return info
    except Exception as e:
        logger.debug(f"Could not read {LAST_DISPLAY_CONFIG_KEY} from config.json: {e}")
    return None


def _match_saved_screen(saved_info: Dict[str, Any], screens: list) -> Optional[QScreen]:
    """Matches a saved display descriptor against currently connected screens."""
    if not saved_info or not screens:
        return None

    saved_name = saved_info.get("name")
    if isinstance(saved_name, str) and saved_name:
        for scr in screens:
            try:
                if scr.name() == saved_name:
                    return scr
            except Exception:
                continue

    saved_geom = saved_info.get("geometry")
    if isinstance(saved_geom, (list, tuple)) and len(saved_geom) == 4:
        try:
            x, y, w, h = (int(v) for v in saved_geom)
            center = QPoint(x + w // 2, y + h // 2)
            for scr in screens:
                if scr.geometry().contains(center):
                    return scr
        except Exception:
            pass

    return None


def save_last_display(screen_or_widget: Any) -> bool:
    """
    Persists the given screen (or widget's current screen) to local config.json.
    Skips headless/offscreen test widgets and display emulation mode.
    """
    from opening_fenix.gui.scaling import scaler

    if scaler.is_emulating or screen_or_widget is None:
        return False

    if isinstance(screen_or_widget, QScreen):
        screen = screen_or_widget
    else:
        try:
            if (
                hasattr(screen_or_widget, "testAttribute")
                and screen_or_widget.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            ):
                return False
        except Exception:
            pass
        screen = get_widget_screen(screen_or_widget)

    if screen is None or not isinstance(screen, QScreen):
        return False

    try:
        geom = screen.geometry()
        payload = {
            "name": screen.name() or "",
            "geometry": [int(geom.x()), int(geom.y()), int(geom.width()), int(geom.height())],
        }
    except Exception as e:
        logger.debug(f"Could not inspect screen geometry for persistence: {e}")
        return False

    try:
        user_dir = get_user_dir()
        os.makedirs(user_dir, exist_ok=True)
        config_path = os.path.join(user_dir, "config.json")
        config: Dict[str, Any] = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    config = loaded
            except Exception:
                config = {}

        if config.get(LAST_DISPLAY_CONFIG_KEY) == payload:
            return True

        config[LAST_DISPLAY_CONFIG_KEY] = payload
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
        return True
    except Exception as e:
        logger.debug(f"Could not save {LAST_DISPLAY_CONFIG_KEY} to config.json: {e}")
        return False


def resolve_target_screen(
    preferred_screen: Optional[QScreen] = None,
    use_saved: bool = True,
) -> Optional[QScreen]:
    """
    Determines the best target QScreen using the priority chain:
    1. preferred_screen (if connected)
    2. saved last_display from config.json (if connected)
    3. screen under the mouse cursor
    4. primary screen
    """
    screens = _get_connected_screens()

    if preferred_screen is not None and _is_screen_connected(preferred_screen):
        return preferred_screen

    if use_saved and screens:
        saved_info = load_last_display_info()
        if saved_info:
            matched = _match_saved_screen(saved_info, screens)
            if matched is not None:
                return matched

    try:
        cursor_screen = QApplication.screenAt(QCursor.pos())
        if cursor_screen is not None:
            return cursor_screen
    except Exception:
        pass

    try:
        return QGuiApplication.primaryScreen()
    except Exception:
        return screens[0] if screens else None


def center_dialog_on_screen(
    dialog: Any,
    screen: Optional[QScreen] = None,
    use_saved: bool = True,
) -> Optional[QScreen]:
    """Centers a top-level dialog on the resolved target screen's availableGeometry."""
    from opening_fenix.gui.scaling import scaler

    target = resolve_target_screen(preferred_screen=screen, use_saved=use_saved)
    if target is None or scaler.is_emulating:
        return target

    try:
        avail = target.availableGeometry()
        size = dialog.size()
        if hasattr(dialog, "sizeHint"):
            hint = dialog.sizeHint()
            w = max(size.width(), hint.width()) if size.width() <= 0 else size.width()
            h = max(size.height(), hint.height()) if size.height() <= 0 else size.height()
        else:
            w, h = size.width(), size.height()

        x = avail.x() + max(0, (avail.width() - w) // 2)
        y = avail.y() + max(0, (avail.height() - h) // 2)
        dialog.move(x, y)
    except Exception:
        pass
    return target


def start_window_system_move(window: Any) -> bool:
    """
    Hands off a frameless window drag to the OS window manager (QWindow.startSystemMove).
    On Windows this prevents multi-monitor coordinate/DPI jumps and enables native Snap.
    Returns True if the OS accepted the system move, False otherwise.
    """
    if window is None:
        return False
    try:
        if hasattr(window, "testAttribute") and window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return False
        handle = window.windowHandle() if hasattr(window, "windowHandle") else None
        if handle is not None and hasattr(handle, "startSystemMove"):
            return bool(handle.startSystemMove())
    except Exception:
        pass
    return False


def position_window_on_screen(
    window: Any,
    screen: Optional[QScreen] = None,
    use_saved: bool = True,
) -> Optional[QScreen]:
    """
    Positions a top-level window onto the resolved target screen's availableGeometry
    so that a subsequent showMaximized() maximizes on the intended display.
    """
    from opening_fenix.gui.scaling import get_available_geometry, scaler

    if scaler.is_emulating:
        try:
            avail_w, avail_h = get_available_geometry()
            window.setGeometry(0, 0, avail_w, avail_h)
        except Exception:
            pass
        return None

    target = resolve_target_screen(preferred_screen=screen, use_saved=use_saved)
    if target is not None:
        try:
            window.setGeometry(target.availableGeometry())
        except Exception:
            pass
    return target
