import os
from PyQt6.QtCore import QObject, QEvent
from PyQt6.QtGui import QIcon, QPalette, QColor
from opening_fenix.core.utils import get_base_path
from opening_fenix.gui.scaling import scale


from opening_fenix.core.logger import logger

_cached_icon = None


class _GlobalTooltipFixFilter(QObject):
    """Ensures every Qt QTipLabel and QComboBox popup renders with an explicit light-mode
    background on Windows, preventing blacked-out tooltips and dropdown menus when triggered
    from widgets whose ancestors have inline setStyleSheet('background-color: transparent;')
    or OS dark-mode bleed."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._applying = False

    def eventFilter(self, obj, event):
        ev_type = event.type()
        if not self._applying and ev_type in (QEvent.Type.Show, QEvent.Type.StyleChange):
            try:
                cls_name = obj.metaObject().className()
                is_tip = obj.objectName() == "qtooltip_label" or cls_name == "QTipLabel"
                if is_tip:
                    css = get_tooltip_style()
                    if obj.styleSheet() != css:
                        self._applying = True
                        try:
                            obj.setStyleSheet(css)
                        finally:
                            self._applying = False
                elif cls_name == "QComboBoxPrivateContainer":
                    css = get_combobox_popup_style()
                    if obj.styleSheet() != css:
                        self._applying = True
                        try:
                            obj.setStyleSheet(css)
                        finally:
                            self._applying = False
            except Exception:
                pass
        return False

def setup_light_palette(app):
    """Enforces standard Qt Light Mode palette across the entire application to prevent OS dark mode bleed."""
    palette = QPalette()
    
    # Standard Light Theme Palette (matching authentic Windows Light Mode)
    window_color = QColor(240, 240, 240)
    window_text = QColor(0, 0, 0)
    base_color = QColor(255, 255, 255)
    text_color = QColor(0, 0, 0)
    button_color = QColor(240, 240, 240)
    button_text = QColor(0, 0, 0)
    
    palette.setColor(QPalette.ColorRole.Window, window_color)
    palette.setColor(QPalette.ColorRole.WindowText, window_text)
    palette.setColor(QPalette.ColorRole.Base, base_color)
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(247, 247, 247))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(62, 39, 35))
    palette.setColor(QPalette.ColorRole.Text, text_color)
    palette.setColor(QPalette.ColorRole.Button, button_color)
    palette.setColor(QPalette.ColorRole.ButtonText, button_text)
    palette.setColor(QPalette.ColorRole.BrightText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(48, 140, 198))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
    
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(120, 120, 120))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(120, 120, 120))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(120, 120, 120))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight, QColor(200, 200, 200))
    app.setPalette(palette)
    
    # Baseline global tooltip styling to prevent OS dark mode bleed on unstyled dialogs/widgets
    if hasattr(app, "styleSheet") and not app.styleSheet():
        try:
            app.setStyleSheet(get_tooltip_style())
        except Exception as e:
            logger.debug(f"Could not set baseline tooltip style: {e}")

    # Install app-wide QTipLabel filter so widgets with inline setStyleSheet() never spawn black tooltips
    if hasattr(app, "installEventFilter") and not getattr(app, "_tooltip_fix_filter", None):
        try:
            flt = _GlobalTooltipFixFilter(app)
            app.installEventFilter(flt)
            app._tooltip_fix_filter = flt
        except Exception as e:
            logger.debug(f"Could not install global tooltip fix filter: {e}")


def set_consistent_icon(window):
    """Sets the application icon for a window or app instance from centralized assets."""
    global _cached_icon
    if _cached_icon is not None:
        if not _cached_icon.isNull():
            window.setWindowIcon(_cached_icon)
        return

    icon = QIcon()
    base_path = get_base_path()
    
    # Path to ICO (Standard for Windows)
    ico_path = os.path.join(base_path, "assets", "Logo", "favicon.ico")
    if os.path.exists(ico_path):
        icon = QIcon(ico_path)
        if not icon.isNull():
            logger.debug(f"Loaded ICO icon from {ico_path}")
    else:
        logger.warning(f"ICO icon not found at {ico_path}")
        
    # Path to PNG (Fallback/Secondary for better scaling)
    png_path = os.path.join(base_path, "assets", "Logo", "Logo.png")
    if os.path.exists(png_path):
        icon.addFile(png_path)
        logger.debug(f"Loaded PNG icon from {png_path}")
    else:
        logger.warning(f"PNG icon not found at {png_path}")
    
    if not icon.isNull():
        _cached_icon = icon
        from PyQt6.QtWidgets import QApplication
        
        # 1. Set on the specific window if one was provided
        if hasattr(window, 'setWindowIcon'):
            window.setWindowIcon(icon)
        
        # 2. Set globally for the entire application to ensure correct taskbar representation
        #    This is crucial for Windows taskbar grouping.
        if QApplication.instance():
            QApplication.instance().setWindowIcon(icon)
    else:
        logger.error("Failed to load any application icon!")


def bring_window_to_front(window):
    """Restores a minimized window/dialog and brings it to the front and activates it."""
    if window is None:
        return
    from PyQt6.QtCore import Qt
    if window.isMinimized() or (window.windowState() & Qt.WindowState.WindowMinimized):
        window.setWindowState(
            (window.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
    window.show()
    window.raise_()
    window.activateWindow()


# Centralized Color Palette

COLORS = {
    "burnt_orange": "#d35400",
    "selection_soft_bg": "#fde8d3",
    "selection_soft_hover_bg": "#fbdcc0",
    "selection_soft_text": "#9a3412",
    "beige": "#fdf6e3",
    "dark_beige": "#efebe9",
    "white": "#ffffff",
    "brown_text": "#3e2723",
    "light_text": "#5d4037",
    "border": "#d7ccc8",
    "button_hover": "#e0e0e0",
    "error_red": "#e74c3c",
    "success_green": "#2ecc71",
    "warning_orange": "#e67e22",
    "info_blue": "#2980b9",
    "dark_accent": "#2c3e50",
    "text_muted": "#7f8c8d",
    "arrow_blue": "rgba(20, 60, 150, 0.5)", # Deep rich blue with 50% opacity
    "glass_bg": "rgba(255, 255, 255, 0.4)",
    "glass_border": "rgba(255, 255, 255, 0.9)",
    "bw_glass_bg": "rgba(255, 255, 255, 0.15)",
    "bw_glass_border": "rgba(255, 255, 255, 0.25)",
    "bw_text": "#111111",
    "bw_sub_text": "#555555",
    "bw_accent": "#000000",
}

def get_chevron_icon_path():
    """Returns the forward-slash path to the chevron dropdown icon for stylesheets."""
    return os.path.join(get_base_path(), "assets", "Icons", "chevron_down.svg").replace("\\", "/")

def get_chevron_up_icon_path():
    """Returns the forward-slash path to the chevron up icon for stylesheets."""
    return os.path.join(get_base_path(), "assets", "Icons", "chevron_up.svg").replace("\\", "/")

def get_checkmark_icon_path():
    """Returns the forward-slash path to the checkmark icon for stylesheets."""
    return os.path.join(get_base_path(), "assets", "Icons", "checkmark.svg").replace("\\", "/")

def get_settings_gear_icon(size: int = 22, color: str = None, y_offset: float = 0.0) -> QIcon:
    """Renders a crisp SVG settings gear QIcon, avoiding Windows emoji font artifacts."""
    from PyQt6.QtCore import Qt, QByteArray, QRectF
    from PyQt6.QtGui import QPixmap, QPainter
    from PyQt6.QtSvg import QSvgRenderer

    icon_color = color or "#a49dae"
    inner_ring_color = color or "#787183"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path fill="{icon_color}" d="M19.14,12.94c0.04,-0.3 0.06,-0.61 0.06,-0.94c0,-0.32 -0.02,-0.64 -0.07,-0.94l2.03,-1.58'
        f'c0.18,-0.14 0.23,-0.41 0.12,-0.61l-1.92,-3.32c-0.12,-0.22 -0.37,-0.29 -0.59,-0.22l-2.39,0.96'
        f'c-0.5,-0.38 -1.03,-0.7 -1.62,-0.94L14.4,2.81c-0.04,-0.24 -0.24,-0.41 -0.48,-0.41h-3.84'
        f'c-0.24,0 -0.43,0.17 -0.47,0.41L9.25,5.35C8.66,5.59 8.12,5.92 7.63,6.29L5.24,5.33'
        f'c-0.22,-0.08 -0.47,0 -0.59,0.22L2.74,8.87C2.62,9.08 2.66,9.34 2.86,9.48l2.03,1.58'
        f'C4.84,11.36 4.8,11.69 4.8,12s0.02,0.64 0.07,0.94l-2.03,1.58c-0.18,0.14 -0.23,0.41 -0.12,0.61'
        f'l1.92,3.32c0.12,0.22 0.37,0.29 0.59,0.22l2.39,-0.96c0.5,0.38 1.03,0.7 1.62,0.94l0.36,2.54'
        f'c0.05,0.24 0.24,0.41 0.48,0.41h3.84c0.24,0 0.44,-0.17 0.47,-0.41l0.36,-2.54'
        f'c0.59,-0.24 1.13,-0.56 1.62,-0.94l2.39,0.96c0.22,0.08 0.47,0 0.59,-0.22l1.92,-3.32'
        f'c0.12,-0.22 0.07,-0.47 -0.12,-0.61L19.14,12.94z '
        f'M12,15.6c-1.98,0 -3.6,-1.62 -3.6,-3.6s1.62,-3.6 3.6,-3.6s3.6,1.62 3.6,3.6S13.98,15.6 12,15.6z"/>'
        f'<path fill="{inner_ring_color}" d="M12,7.2c-2.65,0 -4.8,2.15 -4.8,4.8s2.15,4.8 4.8,4.8s4.8,-2.15 4.8,-4.8S14.65,7.2 12,7.2z '
        f'M12,14.6c-1.44,0 -2.6,-1.16 -2.6,-2.6s1.16,-2.6 2.6,-2.6s2.6,1.16 2.6,2.6S13.44,14.6 12,14.6z"/>'
        f'</svg>'
    )
    px_size = max(16, scale(size))
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    icon = QIcon()
    for dpr in (1, 2, 3):
        pixmap = QPixmap(px_size * dpr, px_size * dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        pixmap.setDevicePixelRatio(dpr)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        renderer.render(painter, QRectF(0, y_offset, px_size, px_size))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def get_cloud_sync_icon(state: str = "synced", size: int = 20, color: str = None) -> QIcon:
    """Renders a crisp HiDPI SVG cloud-sync QIcon (synced, syncing, offline, warning, connect), avoiding Windows emoji artifacts."""
    from PyQt6.QtCore import Qt, QByteArray, QRectF
    from PyQt6.QtGui import QPixmap, QPainter
    from PyQt6.QtSvg import QSvgRenderer

    default_colors = {
        "synced": "#15803d",
        "syncing": "#1d4ed8",
        "offline": "#b45309",
        "warning": "#b91c1c",
        "other_device": "#a16207",
        "connect": "#5d4037",
    }
    stroke = color or default_colors.get(state, "#15803d")

    # Clean 24x24 Lucide-style cloud paths with crisp state glyphs inside
    cloud_outline = (
        f'<path fill="none" stroke="{stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
        f'd="M6.5 19h11a4.5 4.5 0 0 0 .9-8.91A6 6 0 0 0 6.8 8.3 4 4 0 0 0 6.5 19z"/>'
    )

    if state == "synced":
        inner = (
            f'<path fill="none" stroke="{stroke}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M9.5 13.6l1.8 1.8 3.6-3.8"/>'
        )
        body = cloud_outline + inner
    elif state == "syncing":
        inner = (
            f'<path fill="none" stroke="{stroke}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M9.5 13.2a2.6 2.6 0 0 1 4.4-1.5m.6 2.1a2.6 2.6 0 0 1-4.4 1.5"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
            f'points="14.2 10.6 14.2 12.2 12.6 12.2"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
            f'points="9.8 16.4 9.8 14.8 11.4 14.8"/>'
        )
        body = cloud_outline + inner
    elif state == "offline":
        body = (
            f'<path fill="none" stroke="{stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M6.5 19h9.5m3.5-1.1A4.5 4.5 0 0 0 18.4 10.1 6 6 0 0 0 9.6 6.2M6.8 8.3A4 4 0 0 0 6.5 19"/>'
            f'<line x1="3" y1="3" x2="21" y2="21" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
        )
    elif state in ("warning", "other_device"):
        inner = (
            f'<line x1="12" y1="10.2" x2="12" y2="14.2" stroke="{stroke}" stroke-width="2.1" stroke-linecap="round"/>'
            f'<circle cx="12" cy="16.6" r="1.05" fill="{stroke}"/>'
        )
        body = cloud_outline + inner
    else:
        # connect / local
        inner = (
            f'<line x1="12" y1="10.8" x2="12" y2="16.2" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<line x1="9.3" y1="13.5" x2="14.7" y2="13.5" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
        )
        body = cloud_outline + inner

    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    px_size = max(16, scale(size))
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    icon = QIcon()
    for dpr in (1, 2, 3):
        pixmap = QPixmap(px_size * dpr, px_size * dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        pixmap.setDevicePixelRatio(dpr)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        renderer.render(painter, QRectF(0, 0, px_size, px_size))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def get_audit_icon(kind: str, size: int = 16, color: str = None) -> QIcon:
    """Renders crisp HiDPI vector SVG icons for the Repertoire Audit Hub and results workspace."""
    from PyQt6.QtCore import Qt, QByteArray, QRectF
    from PyQt6.QtGui import QPixmap, QPainter
    from PyQt6.QtSvg import QSvgRenderer

    default_colors = {
        "knight": "#3e2723",
        "search_plus": "#5d4037",
        "target": "#5d4037",
        "arrow_up": "#15803d",
        "arrow_down": "#b45309",
        "shield_check": "#5d4037",
        "search": "#9a3412",
        "stop": "#b91c1c",
        "arrow_left": "#5d4037",
        "close": "#78716c",
        "check_circle": "#15803d",
        "play": "#9a3412",
        "pause": "#5d4037",
        "skip_next": "#9a3412",
        "globe": "#9a3412",
        "history": "#5d4037",
        "sparkles": "#166534",
        "info": "#5d4037",
        "shuffle": "#78716c",
    }
    stroke = color or default_colors.get(kind, "#5d4037")

    if kind == "knight":
        body = (
            f'<path fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M7 20h10M8 20l1.5-5.5C9 12.5 7 11.5 7 9.5c0-2 1.8-3.8 4.2-4.8L12 3l2.2 1.7c2.4.7 3.8 2.6 3.8 5.1 '
            f'0 2.7-1.6 4.7-2.6 5.6L16 20M10.5 9.2h.01"/>'
        )
    elif kind == "search_plus":
        body = (
            f'<circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="{stroke}" stroke-width="1.9"/>'
            f'<line x1="15.3" y1="15.3" x2="20" y2="20" stroke="{stroke}" stroke-width="1.9" stroke-linecap="round"/>'
            f'<line x1="10.5" y1="7.8" x2="10.5" y2="13.2" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round"/>'
            f'<line x1="7.8" y1="10.5" x2="13.2" y2="10.5" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round"/>'
        )
    elif kind == "target":
        body = (
            f'<circle cx="12" cy="12" r="8.5" fill="none" stroke="{stroke}" stroke-width="1.8"/>'
            f'<circle cx="12" cy="12" r="4.5" fill="none" stroke="{stroke}" stroke-width="1.8"/>'
            f'<circle cx="12" cy="12" r="1.4" fill="{stroke}"/>'
        )
    elif kind == "arrow_up":
        body = (
            f'<line x1="12" y1="18.5" x2="12" y2="5.5" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="6.5 11 12 5.5 17.5 11"/>'
        )
    elif kind == "arrow_down":
        body = (
            f'<line x1="12" y1="5.5" x2="12" y2="18.5" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="6.5 13 12 18.5 17.5 13"/>'
        )
    elif kind == "shield_check":
        body = (
            f'<path fill="none" stroke="{stroke}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M12 3.2l7 2.8v5.5c0 4.6-3 8.4-7 9.7-4-1.3-7-5.1-7-9.7V6l7-2.8z"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" points="9.2 12.2 11.2 14.2 15.2 10"/>'
        )
    elif kind == "search":
        body = (
            f'<circle cx="11" cy="11" r="6.5" fill="none" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="15.8" y1="15.8" x2="20" y2="20" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
        )
    elif kind == "stop":
        body = (
            f'<rect x="6.5" y="6.5" width="11" height="11" rx="2.2" fill="none" stroke="{stroke}" stroke-width="2"/>'
        )
    elif kind == "arrow_left":
        body = (
            f'<line x1="18.5" y1="12" x2="5.5" y2="12" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="11 6.5 5.5 12 11 17.5"/>'
        )
    elif kind == "close":
        body = (
            f'<line x1="6.5" y1="6.5" x2="17.5" y2="17.5" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<line x1="17.5" y1="6.5" x2="6.5" y2="17.5" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
        )
    elif kind == "play":
        body = (
            f'<polygon points="7.5,5.5 18.5,12 7.5,18.5" fill="none" stroke="{stroke}" stroke-width="2" stroke-linejoin="round"/>'
        )
    elif kind == "pause":
        body = (
            f'<line x1="9" y1="6" x2="9" y2="18" stroke="{stroke}" stroke-width="2.2" stroke-linecap="round"/>'
            f'<line x1="15" y1="6" x2="15" y2="18" stroke="{stroke}" stroke-width="2.2" stroke-linecap="round"/>'
        )
    elif kind == "skip_next":
        body = (
            f'<polygon points="6,6.5 14.5,12 6,17.5" fill="none" stroke="{stroke}" stroke-width="1.9" stroke-linejoin="round"/>'
            f'<line x1="18" y1="6.5" x2="18" y2="17.5" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
        )
    elif kind == "globe":
        body = (
            f'<circle cx="12" cy="12" r="8.5" fill="none" stroke="{stroke}" stroke-width="1.8"/>'
            f'<ellipse cx="12" cy="12" rx="3.8" ry="8.5" fill="none" stroke="{stroke}" stroke-width="1.6"/>'
            f'<line x1="3.8" y1="12" x2="20.2" y2="12" stroke="{stroke}" stroke-width="1.6"/>'
        )
    elif kind == "history":
        body = (
            f'<path fill="none" stroke="{stroke}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4.5 9"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" points="4.5 4.8 4.5 9 8.7 9"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" points="12 8.2 12 12 14.8 13.8"/>'
        )
    elif kind == "sparkles":
        body = (
            f'<path fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
            f'd="M12 3.5l1.7 5.3 5.3 1.7-5.3 1.7-1.7 5.3-1.7-5.3-5.3-1.7 5.3-1.7z"/>'
            f'<line x1="18.5" y1="16" x2="18.5" y2="20" stroke="{stroke}" stroke-width="1.7" stroke-linecap="round"/>'
            f'<line x1="16.5" y1="18" x2="20.5" y2="18" stroke="{stroke}" stroke-width="1.7" stroke-linecap="round"/>'
        )
    elif kind == "info":
        body = (
            f'<circle cx="12" cy="12" r="8.5" fill="none" stroke="{stroke}" stroke-width="1.8"/>'
            f'<line x1="12" y1="11" x2="12" y2="16" stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<circle cx="12" cy="8.2" r="1" fill="{stroke}"/>'
        )
    elif kind == "shuffle":
        body = (
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" points="16 4.5 19.5 8 16 11.5"/>'
            f'<path fill="none" stroke="{stroke}" stroke-width="1.85" stroke-linecap="round" d="M4.5 16h3.2c2.2 0 3.3-2.5 4.3-4s2.1-4 4.3-4h3.2"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" points="16 12.5 19.5 16 16 19.5"/>'
            f'<path fill="none" stroke="{stroke}" stroke-width="1.85" stroke-linecap="round" d="M4.5 8h3.2c1.2 0 2.1.7 2.8 1.7"/>'
            f'<path fill="none" stroke="{stroke}" stroke-width="1.85" stroke-linecap="round" d="M13.5 14.3c.7 1 1.6 1.7 2.8 1.7h3.2"/>'
        )
    else:  # check_circle
        body = (
            f'<circle cx="12" cy="12" r="9" fill="none" stroke="{stroke}" stroke-width="1.85"/>'
            f'<polyline fill="none" stroke="{stroke}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="8.5 12.2 11 14.7 15.8 9.6"/>'
        )

    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    px_size = max(12, scale(size))
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    icon = QIcon()
    for dpr in (1, 2, 3):
        pixmap = QPixmap(px_size * dpr, px_size * dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        pixmap.setDevicePixelRatio(dpr)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        renderer.render(painter, QRectF(0, 0, px_size, px_size))
        painter.end()
        icon.addPixmap(pixmap)
    return icon

def get_indicator_style(accent_color=COLORS['burnt_orange'], border_color="rgba(62, 39, 35, 0.35)", bg_color="rgba(255, 255, 255, 0.85)"):
    """Returns standard styling for QCheckBox and ItemView indicators across the app."""
    hover_accent = "#e67e22" if accent_color == COLORS['burnt_orange'] else accent_color
    return f"""
    QCheckBox::indicator, QTreeWidget::indicator, QTreeView::indicator, QTableWidget::indicator {{
        width: {scale(18)}px;
        height: {scale(18)}px;
        border: 1.5px solid {border_color};
        border-radius: {scale(4)}px;
        background-color: {bg_color};
    }}
    QCheckBox::indicator:hover, QTreeWidget::indicator:hover, QTreeView::indicator:hover, QTableWidget::indicator:hover {{
        border: 1.5px solid {accent_color};
        background-color: #ffffff;
    }}
    QCheckBox::indicator:checked, QTreeWidget::indicator:checked, QTreeView::indicator:checked, QTableWidget::indicator:checked {{
        background-color: {accent_color};
        border: 1.5px solid {accent_color};
        image: url("{get_checkmark_icon_path()}");
    }}
    QCheckBox::indicator:checked:hover, QTreeWidget::indicator:checked:hover, QTreeView::indicator:checked:hover, QTableWidget::indicator:checked:hover {{
        background-color: {hover_accent};
        border: 1.5px solid {hover_accent};
        image: url("{get_checkmark_icon_path()}");
    }}
    QCheckBox::indicator:disabled, QTreeWidget::indicator:disabled, QTreeView::indicator:disabled, QTableWidget::indicator:disabled {{
        background-color: rgba(0, 0, 0, 0.05);
        border: 1.5px solid rgba(0, 0, 0, 0.15);
    }}
    QCheckBox::indicator:checked:disabled, QTreeWidget::indicator:checked:disabled, QTreeView::indicator:checked:disabled, QTableWidget::indicator:checked:disabled {{
        background-color: rgba(180, 180, 180, 0.7);
        border: 1.5px solid rgba(180, 180, 180, 0.7);
        image: url("{get_checkmark_icon_path()}");
    }}
    """

def get_scrollbar_style():
    """Returns a modern, slim scrollbar style string."""
    return f"""
    QScrollBar:vertical {{
        border: none;
        background: transparent;
        width: {scale(8)}px;
        margin: 0px;
    }}
    QScrollBar::handle:vertical {{
        background: rgba(15, 23, 42, 0.28);
        min-height: {scale(30)}px;
        border-radius: {scale(4)}px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: rgba(211, 84, 0, 0.6);
    }}
    QScrollBar::handle:vertical:pressed {{
        background: {COLORS['burnt_orange']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
        background: none;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
    }}

    QScrollBar:horizontal {{
        border: none;
        background: transparent;
        height: {scale(8)}px;
        margin: 0px;
    }}
    QScrollBar::handle:horizontal {{
        background: rgba(15, 23, 42, 0.28);
        min-width: {scale(30)}px;
        border-radius: {scale(4)}px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: rgba(211, 84, 0, 0.6);
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        background: none;
    }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
    }}
    """

def get_spinbox_button_style(border_color=None, divider_color="#f1f5f9", hover_bg="rgba(211, 84, 0, 0.10)"):
    """Returns consistent stacked up/down arrow styling for QSpinBox and QDoubleSpinBox."""
    b_col = border_color or "#e2e8f0"
    return f"""
    QSpinBox::up-button, QDoubleSpinBox::up-button {{
        subcontrol-origin: border;
        subcontrol-position: top right;
        width: {scale(20)}px;
        border-left: 1px solid {b_col};
        border-bottom: 1px solid {divider_color};
        border-top-right-radius: {scale(6)}px;
        background: rgba(15, 23, 42, 0.03);
    }}
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        subcontrol-origin: border;
        subcontrol-position: bottom right;
        width: {scale(20)}px;
        border-left: 1px solid {b_col};
        border-bottom-right-radius: {scale(6)}px;
        background: rgba(15, 23, 42, 0.03);
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover,
    QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
        background: {hover_bg};
    }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
        image: url("{get_chevron_up_icon_path()}");
        width: {scale(8)}px;
        height: {scale(8)}px;
    }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
        image: url("{get_chevron_icon_path()}");
        width: {scale(8)}px;
        height: {scale(8)}px;
    }}
    """

def get_combobox_popup_style():
    """Explicit light-mode QComboBox popup styling to prevent blacked-out dropdowns on Windows
    when an ancestor widget sets 'background-color: transparent;'."""
    return f"""
    QFrame, QAbstractItemView, QListView {{
        background-color: {COLORS['beige']};
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['border']};
        border-radius: {scale(6)}px;
        outline: none;
    }}
    QAbstractItemView::item, QListView::item {{
        padding: {scale(5)}px {scale(10)}px;
        color: {COLORS['brown_text']};
        background-color: {COLORS['beige']};
    }}
    QAbstractItemView::item:hover, QListView::item:hover {{
        background-color: {COLORS['selection_soft_bg']};
        color: {COLORS['selection_soft_text']};
    }}
    QAbstractItemView::item:selected, QListView::item:selected {{
        background-color: {COLORS['selection_soft_bg']};
        color: {COLORS['selection_soft_text']};
    }}
    """


def get_tooltip_style():
    """Consistent, sharp tooltip styling across the entire application to prevent blacked-out OS dark mode glitches."""
    return f"""
    QToolTip, QLabel#qtooltip_label {{
        background-color: #ffffff;
        color: {COLORS['brown_text']};
        border: 1px solid rgba(0, 0, 0, 0.25);
        border-radius: {scale(6)}px;
        padding: {scale(5)}px {scale(8)}px;
        font-family: 'Segoe UI', 'Inter', 'Arial', sans-serif;
        font-size: {scale(12)}px;
        font-weight: 500;
    }}
    """

# Stylesheet for the MainWindow (Training Hub)
def get_main_window_style():
    return f"""
    QMainWindow {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {COLORS['beige']}, stop:1 #d1bfae); }}
    QWidget {{ font-family: 'Segoe UI', 'Arial'; font-size: {scale(14)}px; color: {COLORS['brown_text']}; }}
    
    #CustomTitleBar {{ 
        background-color: transparent; 
        border: none;
    }}
    
    #TopBar {{ 
        background-color: transparent; 
        border: none; 
    }}
    
    *[class="GlassPill"] {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(5)}px {scale(20)}px;
    }}
    *[class="GlassPill"]:hover {{
        background-color: rgba(255, 255, 255, 0.7);
    }}
    QScrollArea[class="GlassPill"] {{
        padding: {scale(5)}px {scale(8)}px;
    }}
    #KandidatenPill {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(5)}px {scale(20)}px;
    }}
    #EngineAnalysisPill, #CommonMovesPill {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(4)}px {scale(8)}px;
    }}
    #TranspositionPill, #OverhaulMainCard {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(5)}px {scale(20)}px;
    }}
    
    QPushButton#RepoTab {{ 
        background-color: transparent; 
        border: none; 
        border-bottom: {scale(3)}px solid transparent;
        padding: {scale(6)}px {scale(10)}px {scale(3)}px {scale(10)}px; 
        font-size: {scale(14)}px; 
        font-weight: bold; 
        color: {COLORS['light_text']}; 
    }}
    QPushButton#RepoTab:hover {{ color: {COLORS['burnt_orange']}; background-color: {COLORS['glass_bg']}; border-radius: {scale(5)}px; }}
    QPushButton#RepoTab:checked {{ 
        color: {COLORS['burnt_orange']}; 
        border-bottom: {scale(3)}px solid {COLORS['burnt_orange']}; 
    }}
    
    #BoardPanel, #SidePanel {{ 
        background-color: {COLORS['glass_bg']}; 
        border-radius: {scale(15)}px; 
        border: 1px solid {COLORS['glass_border']}; 
    }}
    
    QTextBrowser#NotationView {{ 
        background-color: transparent; 
        border: none; 
        font-size: {scale(18)}px; 
        line-height: 1.5; 
    }}
    
    QPushButton#ActionButton {{ 
        background-color: {COLORS['dark_beige']}; 
        border: 1px solid {COLORS['border']}; 
        border-radius: {scale(25)}px; 
        padding: {scale(5)}px {scale(15)}px; 
        font-size: {scale(18)}px; 
        min-height: {scale(40)}px; 
    }}
    QPushButton#ActionButton:hover:!checked {{ background-color: {COLORS['button_hover']}; }}
    QPushButton#ActionButton:checked {{ 
        background-color: {COLORS['selection_soft_bg']}; 
        color: {COLORS['selection_soft_text']}; 
        border: 2px solid {COLORS['burnt_orange']}; 
    }}
    QPushButton#ActionButton:checked:hover {{
        background-color: {COLORS['selection_soft_hover_bg']};
    }}
    
    QPushButton#StartButton {{ 
        background-color: {COLORS['burnt_orange']}; 
        color: white; 
        border-radius: {scale(25)}px; 
        font-size: {scale(18)}px; 
        font-weight: bold; 
        padding: {scale(15)}px; 
    }}
    QPushButton#StartButton:hover {{ background-color: #e67e22; }}
    QPushButton#StartButton:disabled {{ background-color: #bdc3c7; }}
    
    QMenu {{
        background-color: {COLORS['beige']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(8)}px;
        padding: {scale(4)}px 0px;
    }}
    QMenu::item {{
        padding: {scale(8)}px {scale(20)}px;
        color: {COLORS['brown_text']};
        font-size: {scale(14)}px;
    }}
    QMenu::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
        margin: 0px {scale(4)}px;
    }}
    QMenu::separator {{
        height: 1px;
        background-color: {COLORS['glass_border']};
        margin: {scale(4)}px {scale(10)}px;
    }}

    QComboBox QAbstractItemView {{
        min-width: {scale(75)}px;
        background-color: {COLORS['beige']};
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(6)}px;
        selection-background-color: rgba(211, 84, 0, 0.15);
        selection-color: {COLORS['burnt_orange']};
        padding: {scale(4)}px;
        outline: none;
    }}
    QComboBox QAbstractItemView::item {{
        padding: {scale(6)}px {scale(10)}px;
        min-height: {scale(24)}px;
        color: {COLORS['brown_text']};
    }}
    QComboBox QAbstractItemView::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
    }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}
    
    /* Global Indicator Styling */
    {get_indicator_style()}
    
    /* Global Scrollbar Branding */
    {get_scrollbar_style()}
    
    /* Ensure Notation View (QScrollArea) picks it up */
    QScrollArea QScrollBar:vertical, QTextBrowser QScrollBar:vertical {{
        width: {scale(10)}px;
    }}
    """



# Stylesheet for the CreatorWindow
def get_creator_window_style():
    return f"""
    QMainWindow {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {COLORS['beige']}, stop:1 #d1bfae); }}
    QWidget {{ font-family: 'Segoe UI'; font-size: {scale(14)}px; color: {COLORS['brown_text']}; }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}

    /* Scrollbars styling for Creator Window */
    {get_scrollbar_style()}
    
    QScrollArea QScrollBar:vertical, QTextBrowser QScrollBar:vertical, QTableWidget QScrollBar:vertical, QTreeWidget QScrollBar:vertical {{
        width: {scale(10)}px;
    }}
    
    #CustomTitleBar {{ 
        background-color: transparent; 
        border: none;
    }}
    
    #BoardPanel, #SidePanel {{ 
        background-color: {COLORS['glass_bg']}; 
        border-radius: {scale(15)}px; 
        border: 1px solid {COLORS['glass_border']}; 
    }}

    *[class="GlassPill"] {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(4)}px {scale(20)}px;
        min-height: {scale(32)}px;
    }}
    *[class="GlassPill"]:hover {{
        background-color: rgba(255, 255, 255, 0.7);
    }}
    QPushButton[class="GlassPill"]:checked {{
        background-color: {COLORS['selection_soft_bg']};
        color: {COLORS['selection_soft_text']};
        border: 1.5px solid {COLORS['burnt_orange']};
    }}
    QPushButton[class="GlassPill"]:checked:hover {{
        background-color: {COLORS['selection_soft_hover_bg']};
    }}
    #KandidatenPill {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(4)}px {scale(20)}px;
        min-height: {scale(32)}px;
    }}
    #EngineAnalysisPill, #CommonMovesPill, #TranspositionPill {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(4)}px {scale(5)}px;
        min-height: {scale(32)}px;
    }}
    #OverhaulMainCard {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding: {scale(4)}px {scale(20)}px;
        min-height: {scale(32)}px;
    }}
    #OverhaulStatsCard:hover {{
        background-color: rgba(255, 255, 255, 0.4);
    }}
    
    QGroupBox {{ 
        border: 1px solid {COLORS['glass_border']}; 
        border-radius: {scale(12)}px; 
        margin-top: 1.5em; 
        font-weight: bold; 
        font-size: {scale(13)}px;
        background-color: rgba(255, 255, 255, 0.1); 
        padding: {scale(15)}px; 
    }}
    QGroupBox::title {{ 
        subcontrol-origin: margin; 
        left: {scale(10)}px; 
        padding: 0 {scale(5)}px; 
        color: {COLORS['brown_text']};
    }}
    
    QTreeWidget, QTableWidget {{ 
        background-color: transparent; 
        border: none;
        outline: none;
    }}
    QTreeWidget::item {{
        border-bottom: 1px solid rgba(0, 0, 0, 0.05);
        padding: {scale(4)}px;
    }}
    QTreeWidget::item:hover:!selected {{
        background-color: rgba(211, 84, 0, 0.08);
    }}
    QTreeWidget::item:selected, QTreeWidget::item:selected:!active {{
        background-color: {COLORS['selection_soft_bg']};
        color: {COLORS['selection_soft_text']};
        border-bottom: 1px solid transparent;
    }}
    QTreeWidget::item:selected:hover {{
        background-color: {COLORS['selection_soft_hover_bg']};
        color: {COLORS['selection_soft_text']};
    }}
    QTreeWidget#CandidateMovesTree::item:selected,
    QTreeWidget#CandidateMovesTree::item:selected:!active,
    QTreeWidget#CandidateMovesTree::item:selected:hover {{
        background-color: transparent;
        color: {COLORS['selection_soft_text']};
        border-bottom: 1px solid transparent;
    }}
    
    QTableWidget {{
        selection-background-color: rgba(211, 84, 0, 0.15);
        selection-color: {COLORS['brown_text']};
    }}
    QTableWidget::item {{
        border-bottom: 1px solid rgba(0, 0, 0, 0.05);
        padding: {scale(4)}px;
        border-radius: 0px;
    }}
    QTableWidget::item:hover {{
        background-color: rgba(211, 84, 0, 0.08);
    }}
    QTableWidget::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['brown_text']};
        border-radius: 0px;
    }}
    
    /* Indicator Styling for Candidate Moves & Checkboxes */
    {get_indicator_style()}
    
    QTreeWidget::item:selected QTreeWidget::indicator:checked, QTableWidget::item:selected QTableWidget::indicator:checked {{
        border: 1.5px solid {COLORS['burnt_orange']};
    }}
    QTreeWidget::item:selected QTreeWidget::indicator:unchecked, QTableWidget::item:selected QTableWidget::indicator:unchecked {{
        border: 1.5px solid rgba(211, 84, 0, 0.55);
        background-color: #ffffff;
    }}

    QTabWidget::pane {{
        border: none;
        background: transparent;
    }}
    QTabBar::tab {{
        background: transparent;
        padding: {scale(8)}px {scale(16)}px;
        margin-right: {scale(4)}px;
        border-radius: {scale(12)}px;
        font-weight: bold;
    }}
    QTabBar::tab:selected {{
        background: rgba(255, 255, 255, 0.5);
        border: 1px solid {COLORS['glass_border']};
    }}
    QTabBar::tab:hover:!selected {{
        background: rgba(255, 255, 255, 0.3);
    }}

    QPushButton[class="SymbolButton"] {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(4)}px;
        font-weight: bold;
        font-size: {scale(16)}px;
        padding: 0px;
    }}
    QPushButton[class="SymbolButton"]:hover {{
        background-color: rgba(255, 255, 255, 0.7);
    }}

    QHeaderView::section {{
        background-color: transparent;
        color: {COLORS['brown_text']};
        font-weight: bold;
        padding: {scale(5)}px;
        border: none;
        border-bottom: {scale(2)}px solid {COLORS['glass_border']};
    }}
    
    QFrame {{ /* Affects self.tree_group and other inner container frames */
        background-color: transparent; 
        border: none;
    }}
    
    QComboBox {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding-left: {scale(12)}px;
        padding-right: {scale(26)}px;
        min-height: {scale(32)}px;
    }}
    QComboBox[class="SmallCombo"] {{
        border-radius: {scale(10)}px;
        padding-right: {scale(2)}px;
        padding-left: {scale(2)}px;
    }}
    QComboBox[class="SmallCombo"] QLineEdit {{
        background: transparent;
        border: none;
        padding: 0px;
        margin: 0px;
    }}
    QComboBox::drop-down {{
        border: none;
        width: {scale(20)}px;
        subcontrol-origin: padding;
        subcontrol-position: center right;
    }}
    QComboBox[class="SmallCombo"]::drop-down {{
        width: 0px;
    }}
    QComboBox::down-arrow {{
        image: url("{get_chevron_icon_path()}");
        width: {scale(11)}px;
        height: {scale(11)}px;
    }}
    QComboBox[class="SmallCombo"]::down-arrow {{
        image: none;
    }}
    QComboBox QAbstractItemView {{
        min-width: {scale(75)}px;
        background-color: {COLORS['beige']};
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(8)}px;
        selection-background-color: rgba(211, 84, 0, 0.15);
        selection-color: {COLORS['burnt_orange']};
        padding: {scale(4)}px;
        outline: none;
    }}
    QComboBox QAbstractItemView::item {{
        padding: {scale(6)}px {scale(12)}px;
        min-height: {scale(24)}px;
        color: {COLORS['brown_text']};
    }}
    QComboBox QAbstractItemView::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
    }}

    QLineEdit, QSpinBox {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(15)}px;
        padding-left: {scale(12)}px;
        padding-right: {scale(12)}px;
        min-height: {scale(32)}px;
        color: {COLORS['brown_text']};
        selection-background-color: rgba(211, 84, 0, 0.3);
    }}
    
    QSpinBox::up-button, QSpinBox::down-button {{
        width: {scale(30)}px;
        background: transparent;
        border: none;
        subcontrol-origin: padding;
        padding-right: {scale(10)}px;
    }}
    
    QPlainTextEdit {{
        background-color: {COLORS['glass_bg']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(12)}px;
        padding: {scale(8)}px;
        color: {COLORS['brown_text']};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus {{
        border: 1px solid {COLORS['burnt_orange']};
        background-color: rgba(255, 255, 255, 0.6);
    }}

    QTableWidget {{
        background-color: transparent;
        alternate-background-color: rgba(0, 0, 0, 0.02);
        gridline-color: rgba(0, 0, 0, 0.05);
    }}

    QSplitter::handle {{ background-color: transparent; }}

    QMenu {{
        background-color: {COLORS['beige']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(8)}px;
        padding: {scale(4)}px 0px;
    }}
    QMenu::item {{
        padding: {scale(8)}px {scale(20)}px;
        color: {COLORS['brown_text']};
        font-size: {scale(14)}px;
    }}
    QMenu::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
        margin: 0px {scale(4)}px;
    }}
    QMenu::separator {{
        height: 1px;
        background-color: {COLORS['glass_border']};
        margin: {scale(4)}px {scale(10)}px;
    }}
"""



# Stylesheet for the Main Toolbar in CreatorWindow
def get_creator_toolbar_style():
    return f"""
    QToolBar {{ 
        background: transparent; 
        border: none; 
        spacing: {scale(10)}px; 
        padding: 0px; 
        margin: 0px;
    }}
    QToolBar QPushButton, QToolBar QComboBox {{ 
        background-color: {COLORS['glass_bg']}; 
        border: 1px solid {COLORS['glass_border']}; 
        font-weight: bold; 
        font-size: {scale(14)}px; 
        color: {COLORS['brown_text']}; 
        padding: {scale(4)}px {scale(18)}px;
        border-radius: {scale(20)}px;
        min-height: {scale(40)}px;
        max-height: {scale(40)}px;
    }}
    QToolBar QPushButton#ActiveRepoButton {{
        padding-top: {scale(4)}px;
        padding-bottom: {scale(4)}px;
        padding-left: 0px;
        padding-right: 0px;
    }}
    QToolBar QPushButton:hover, QToolBar QComboBox:hover {{ 
        background-color: rgba(255, 255, 255, 0.7); 
    }}
    QToolBar QComboBox {{
        padding-left: {scale(14)}px;
        padding-right: {scale(26)}px;
    }}
    QToolBar QComboBox::drop-down {{
        border: none;
        width: {scale(22)}px;
        subcontrol-origin: padding;
        subcontrol-position: center right;
    }}
    QToolBar QComboBox::down-arrow {{
        image: url("{get_chevron_icon_path()}");
        width: {scale(11)}px;
        height: {scale(11)}px;
    }}
    QToolButton {{ 
        background-color: {COLORS['glass_bg']}; 
        border: 1px solid {COLORS['glass_border']}; 
        font-weight: bold; 
        font-size: {scale(14)}px; 
        color: {COLORS['brown_text']}; 
        padding: {scale(4)}px {scale(18)}px;
        border-radius: {scale(20)}px;
        min-height: {scale(40)}px;
        margin: 0px;
    }}
    QToolButton:hover {{ 
        background-color: rgba(255, 255, 255, 0.7); 
    }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}
    """




# Stylesheet for RepoSettingsDialog
def get_repo_settings_style():
    return f"""
    QDialog {{ 
        background-color: {COLORS['beige']}; 
    }}
    QWidget {{ font-family: 'Segoe UI'; font-size: {scale(14)}px; color: {COLORS['brown_text']}; }}
    
    QListWidget#Sidebar {{ 
        background-color: {COLORS['glass_bg']}; 
        border: none; 
        border-right: 1px solid {COLORS['glass_border']}; 
        outline: none; 
    }}
    QListWidget#Sidebar::item {{ padding: {scale(15)}px; font-weight: bold; border-bottom: 1px solid {COLORS['glass_border']}; }}
    QListWidget#Sidebar::item:selected {{ 
        background-color: {COLORS['glass_bg']}; 
        color: {COLORS['burnt_orange']}; 
    }}
    
    QGroupBox {{ 
        border: 1px solid {COLORS['glass_border']}; 
        border-radius: {scale(10)}px; 
        margin-top: 1.5em; 
        font-weight: bold; 
        background-color: {COLORS['glass_bg']}; 
        padding: {scale(15)}px; 
    }}
    QGroupBox::title {{ subcontrol-origin: margin; left: {scale(10)}px; padding: 0 {scale(5)}px; }}
    
    QPushButton {{ 
        background-color: {COLORS['glass_bg']}; 
        border: 1px solid {COLORS['glass_border']}; 
        border-radius: {scale(20)}px; 
        padding: {scale(8)}px {scale(15)}px; 
        font-weight: bold; 
    }}
    QPushButton:hover {{ 
        background-color: rgba(211, 84, 0, 0.1); 
        border-color: {COLORS['burnt_orange']};
    }}
    
    QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{ 
        background-color: {COLORS['glass_bg']}; 
        border: 1px solid {COLORS['glass_border']}; 
        border-radius: {scale(15)}px; 
        padding: {scale(5)}px; 
        color: {COLORS['brown_text']};
    }}

    QComboBox QAbstractItemView {{
        min-width: {scale(75)}px;
        background-color: {COLORS['beige']};
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(6)}px;
        selection-background-color: rgba(211, 84, 0, 0.15);
        selection-color: {COLORS['burnt_orange']};
        padding: {scale(4)}px;
        outline: none;
    }}
    QComboBox QAbstractItemView::item {{
        padding: {scale(6)}px {scale(10)}px;
        min-height: {scale(24)}px;
        color: {COLORS['brown_text']};
    }}
    QComboBox QAbstractItemView::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
    }}
    
    QSplitter::handle {{ background-color: transparent; }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}
    
    /* Indicator Styling */
    {get_indicator_style()}
    """


# Stylesheet for ExportDialog
def get_export_dialog_style():
    return f"""
    QDialog {{ 
        background-color: {COLORS['beige']}; 
    }}
    QWidget {{ font-family: 'Segoe UI'; font-size: {scale(14)}px; color: {COLORS['brown_text']}; }}
    
    QGroupBox {{ 
        border: 1px solid {COLORS['glass_border']}; 
        border-radius: {scale(15)}px; 
        margin-top: 1.5em; 
        font-weight: bold; 
        background-color: {COLORS['glass_bg']}; 
        padding: {scale(15)}px; 
    }}
    QGroupBox::title {{ subcontrol-origin: margin; left: {scale(10)}px; padding: 0 {scale(5)}px; }}
    
    QPushButton {{ 
        background-color: rgba(255, 255, 255, 0.78); 
        border: 1px solid {COLORS['border']}; 
        border-radius: {scale(8)}px; 
        padding: {scale(8)}px {scale(18)}px; 
        font-weight: bold; 
        color: {COLORS['brown_text']};
    }}
    QPushButton:hover {{ 
        background-color: rgba(211, 84, 0, 0.1); 
        border-color: {COLORS['burnt_orange']};
    }}
    
    QPushButton#PrimaryButton {{
        background-color: {COLORS['burnt_orange']};
        color: white;
        border: 1px solid {COLORS['burnt_orange']};
    }}
    QPushButton#PrimaryButton:hover {{
        background-color: #e67e22;
    }}
    
    QSpinBox {{ 
        background-color: {COLORS['glass_bg']}; 
        border: 1px solid {COLORS['glass_border']}; 
        border-radius: {scale(15)}px; 
        padding: {scale(5)}px; 
    }}

    QComboBox {{
        background-color: rgba(255, 255, 255, 0.85);
        border: 1px solid {COLORS['border']};
        border-radius: {scale(8)}px;
        padding: {scale(5)}px {scale(28)}px {scale(5)}px {scale(10)}px;
        min-height: {scale(22)}px;
        color: {COLORS['brown_text']};
    }}
    QComboBox:hover {{
        background-color: #ffffff;
        border-color: {COLORS['burnt_orange']};
    }}
    QComboBox:disabled {{
        background-color: rgba(255, 255, 255, 0.45);
        color: rgba(62, 39, 35, 0.45);
        border: 1px solid rgba(215, 204, 200, 0.65);
    }}
    QComboBox::drop-down {{
        subcontrol-origin: border;
        subcontrol-position: center right;
        width: {scale(24)}px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url("{get_chevron_icon_path()}");
        width: {scale(10)}px;
        height: {scale(10)}px;
    }}

    QComboBox QAbstractItemView {{
        min-width: {scale(75)}px;
        background-color: {COLORS['beige']};
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(6)}px;
        selection-background-color: rgba(211, 84, 0, 0.15);
        selection-color: {COLORS['burnt_orange']};
        padding: {scale(4)}px;
        outline: none;
    }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}
    
    /* Indicator Styling */
    {get_indicator_style()}
    """


# Modern Scannable Style for Unified Settings Dialog (Concept 2 + Warm Fenix Accents)
def get_bw_glass_style():
    return f"""
    /* Base theme token preserved for compatibility: #f5f5f7 */
    QDialog {{ 
        background-color: #f8fafc; 
    }}
    QWidget {{ 
        font-family: 'Segoe UI', 'Inter', 'Roboto'; 
        font-size: {scale(13)}px; 
        color: #0f172a; 
    }}
    
    QListWidget#Sidebar {{ 
        background-color: #f1f5f9; 
        border: none; 
        border-right: 1px solid #e2e8f0; 
        outline: none; 
    }}
    QListWidget#Sidebar::item {{ 
        padding: {scale(12)}px {scale(14)}px; 
        font-weight: 600; 
        color: #475569;
        border-radius: {scale(8)}px;
        margin: {scale(3)}px {scale(6)}px;
    }}
    QListWidget#Sidebar::item:hover {{
        background-color: rgba(15, 23, 42, 0.04);
        color: #0f172a;
    }}
    QListWidget#Sidebar::item:selected {{ 
        background-color: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
    }}
    
    QGroupBox {{ 
        border: 1px solid #e2e8f0; 
        border-radius: {scale(12)}px; 
        margin-top: {scale(24)}px; 
        font-weight: 700; 
        font-size: {scale(12)}px;
        background-color: #ffffff; 
        padding: {scale(18)}px {scale(20)}px; 
    }}
    QGroupBox::title {{ 
        subcontrol-origin: margin; 
        subcontrol-position: top left;
        left: {scale(4)}px; 
        top: {scale(2)}px;
        padding: 0 {scale(4)}px; 
        color: #475569;
        font-weight: 700;
        font-size: {scale(11)}px;
        background-color: transparent;
    }}
    QFrame#HairlineRow {{
        background-color: transparent;
        border: none;
        border-bottom: 1px solid #f1f5f9;
    }}
    QFrame#HairlineRowLast {{
        background-color: transparent;
        border: none;
    }}
    QFrame#PageHeader {{
        background-color: transparent;
        border: none;
    }}
    
    QPushButton {{ 
        background-color: #ffffff; 
        border: 1px solid #cbd5e1; 
        border-radius: {scale(8)}px; 
        padding: {scale(7)}px {scale(14)}px; 
        font-weight: 600; 
        font-size: {scale(12)}px;
        color: #0f172a;
    }}
    QPushButton:hover {{ 
        background-color: #f8fafc; 
        border-color: #94a3b8;
    }}
    QPushButton:pressed {{
        background-color: #f1f5f9;
    }}
    QPushButton[class="Primary"] {{
        background-color: #0f172a;
        color: #ffffff;
        border: 1px solid #0f172a;
        font-weight: 700;
    }}
    QPushButton[class="Primary"]:hover {{
        background-color: #1e293b;
        border-color: #1e293b;
    }}
    QPushButton[class="Primary"]:pressed {{
        background-color: #334155;
    }}
    QPushButton[class="Danger"] {{
        background-color: #fef2f2;
        color: #b91c1c;
        border: 1px solid #fecaca;
        font-weight: 600;
    }}
    QPushButton[class="Danger"]:hover {{
        background-color: #fee2e2;
        border-color: #fca5a5;
        color: #991b1b;
    }}
    QPushButton[class="Danger"]:pressed {{
        background-color: #fecaca;
    }}
    QPushButton[class="TableIconBtn"] {{
        background-color: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: {scale(6)}px;
        padding: 0px;
        min-width: 0px;
        min-height: 0px;
        font-size: {scale(13)}px;
        font-weight: 700;
        color: #0f172a;
    }}
    QPushButton[class="TableIconBtn"]:hover {{
        background-color: #f1f5f9;
        border-color: #94a3b8;
    }}
    QPushButton[class="TableIconBtn"]:pressed {{
        background-color: #e2e8f0;
    }}
    QPushButton[class="TableCompactBtn"] {{
        background-color: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: {scale(6)}px;
        padding: {scale(2)}px {scale(10)}px;
        min-height: 0px;
        font-size: {scale(11)}px;
        font-weight: 600;
        color: #0f172a;
    }}
    QPushButton[class="TableCompactBtn"]:hover {{
        background-color: #f8fafc;
        border-color: #94a3b8;
    }}
    QPushButton[class="TableCompactBtn"]:pressed {{
        background-color: #f1f5f9;
    }}
    
    QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{ 
        background-color: #f8fafc; 
        border: 1px solid #cbd5e1; 
        border-radius: {scale(8)}px; 
        padding: {scale(6)}px {scale(10)}px; 
        color: #0f172a;
        font-weight: 500;
        min-height: {scale(20)}px;
    }}
    QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QPlainTextEdit:hover {{
        background-color: #ffffff;
        border-color: #94a3b8;
    }}
    QComboBox {{
        background-color: #f8fafc;
        border: 1px solid #cbd5e1;
        border-radius: {scale(8)}px;
        padding-left: {scale(12)}px;
        padding-right: {scale(30)}px;
        padding-top: {scale(6)}px;
        padding-bottom: {scale(6)}px;
        color: #0f172a;
        font-weight: 600;
        min-height: {scale(20)}px;
    }}
    QComboBox:hover {{
        background-color: #ffffff;
        border-color: #94a3b8;
    }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{
        background-color: #ffffff;
        border: 1.5px solid #0f172a;
    }}

    QSlider::groove:horizontal {{
        border: none;
        height: {scale(6)}px;
        background: #e2e8f0;
        border-radius: {scale(3)}px;
    }}
    QSlider::sub-page:horizontal {{
        background: #0f172a;
        border-radius: {scale(3)}px;
    }}
    QSlider::add-page:horizontal {{
        background: #e2e8f0;
        border-radius: {scale(3)}px;
    }}
    QSlider::handle:horizontal {{
        background: #ffffff;
        border: 2px solid #0f172a;
        width: {scale(16)}px;
        height: {scale(16)}px;
        margin: -{scale(5)}px 0;
        border-radius: {scale(9)}px;
    }}
    QSlider::handle:horizontal:hover {{
        background: #f8fafc;
        border-color: #334155;
    }}
    
    QSpinBox::up-button, QDoubleSpinBox::up-button,
    QSpinBox[class="TablePillSpinBox"]::up-button, NoWheelSpinBox[class="TablePillSpinBox"]::up-button {{
        subcontrol-origin: border;
        subcontrol-position: top right;
        width: {scale(20)}px;
        border-left: 1px solid #e2e8f0;
        border-bottom: 1px solid #f1f5f9;
        border-top-right-radius: {scale(7)}px;
        background: rgba(15, 23, 42, 0.02);
    }}
    QSpinBox::down-button, QDoubleSpinBox::down-button,
    QSpinBox[class="TablePillSpinBox"]::down-button, NoWheelSpinBox[class="TablePillSpinBox"]::down-button {{
        subcontrol-origin: border;
        subcontrol-position: bottom right;
        width: {scale(20)}px;
        border-left: 1px solid #e2e8f0;
        border-bottom-right-radius: {scale(7)}px;
        background: rgba(15, 23, 42, 0.02);
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover,
    QSpinBox[class="TablePillSpinBox"]::up-button:hover, NoWheelSpinBox[class="TablePillSpinBox"]::up-button:hover,
    QSpinBox[class="TablePillSpinBox"]::down-button:hover, NoWheelSpinBox[class="TablePillSpinBox"]::down-button:hover {{
        background: rgba(211, 84, 0, 0.10);
    }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,
    QSpinBox[class="TablePillSpinBox"]::up-arrow, NoWheelSpinBox[class="TablePillSpinBox"]::up-arrow {{
        image: url("{get_chevron_up_icon_path()}");
        width: {scale(8)}px;
        height: {scale(8)}px;
    }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow,
    QSpinBox[class="TablePillSpinBox"]::down-arrow, NoWheelSpinBox[class="TablePillSpinBox"]::down-arrow {{
        image: url("{get_chevron_icon_path()}");
        width: {scale(8)}px;
        height: {scale(8)}px;
    }}

    QSpinBox[class="TablePillSpinBox"], NoWheelSpinBox[class="TablePillSpinBox"] {{
        background-color: #f8fafc;
        border: 1px solid #cbd5e1;
        border-radius: {scale(8)}px;
        padding-left: {scale(8)}px;
        padding-right: {scale(24)}px;
        color: #0f172a;
        font-weight: 600;
        font-size: {scale(13)}px;
    }}
    QSpinBox[class="TablePillSpinBox"]:hover, NoWheelSpinBox[class="TablePillSpinBox"]:hover {{
        background-color: #ffffff;
        border-color: #94a3b8;
    }}
    QSpinBox[class="TablePillSpinBox"]:focus, NoWheelSpinBox[class="TablePillSpinBox"]:focus {{
        background-color: #ffffff;
        border: 1.5px solid {COLORS['burnt_orange']};
    }}

    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: center right;
        width: {scale(24)}px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url("{get_chevron_icon_path()}");
        width: {scale(11)}px;
        height: {scale(11)}px;
    }}

    QComboBox QAbstractItemView {{
        min-width: {scale(75)}px;
        background-color: #ffffff;
        color: #0f172a;
        selection-background-color: #fff7ed;
        selection-color: {COLORS['burnt_orange']};
        border: 1px solid #cbd5e1;
        border-radius: {scale(8)}px;
        padding: {scale(4)}px;
        outline: none;
    }}
    QComboBox QAbstractItemView::item {{
        padding: {scale(6)}px {scale(12)}px;
        min-height: {scale(24)}px;
        color: #0f172a;
        border-radius: {scale(4)}px;
    }}
    QComboBox QAbstractItemView::item:selected {{
        background-color: #fff7ed;
        color: {COLORS['burnt_orange']};
        font-weight: 600;
    }}

    QMenu {{
        background-color: #ffffff;
        color: #0f172a;
        border: 1px solid #cbd5e1;
        border-radius: {scale(8)}px;
        padding: {scale(4)}px 0px;
    }}
    QMenu::item {{
        padding: {scale(8)}px {scale(20)}px;
        color: #0f172a;
    }}
    QMenu::item:selected {{
        background-color: #fff7ed;
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
        margin: 0px {scale(4)}px;
    }}

    QTableWidget {{
        background-color: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: {scale(10)}px;
        gridline-color: #f1f5f9;
        alternate-background-color: #f8fafc;
    }}
    QHeaderView::section {{
        background-color: #f8fafc;
        color: #475569;
        padding: {scale(8)}px {scale(10)}px;
        border: none;
        border-bottom: 1px solid #e2e8f0;
        font-weight: 700;
        font-size: {scale(12)}px;
    }}

    QProgressBar {{
        background-color: #f1f5f9;
        border: 1px solid #e2e8f0;
        border-radius: {scale(6)}px;
        text-align: center;
        font-size: {scale(11)}px;
        font-weight: 600;
        color: #0f172a;
    }}
    QProgressBar::chunk {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {COLORS['burnt_orange']}, stop:1 #ea580c);
        border-radius: {scale(5)}px;
    }}
    QProgressBar[class="SuccessBar"]::chunk {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #10b981, stop:1 #059669);
        border-radius: {scale(5)}px;
    }}

    QPushButton[class="BatchActionBtn"] {{
        background-color: {COLORS['burnt_orange']};
        color: white;
        border: none;
        border-radius: {scale(8)}px;
        font-size: {scale(14)}px;
        font-weight: 700;
        padding: {scale(8)}px {scale(24)}px;
    }}
    QPushButton[class="BatchActionBtn"]:hover {{
        background-color: #ea580c;
    }}
    QPushButton[class="BatchActionBtn"]:pressed {{
        background-color: #c2410c;
    }}
    QPushButton[class="BatchActionBtn"]:disabled {{
        background-color: #cbd5e1;
        color: #94a3b8;
    }}

    QPushButton[class="SmallBtn"] {{
        background-color: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: {scale(6)}px;
        padding: {scale(4)}px {scale(12)}px;
        font-size: {scale(12)}px;
        font-weight: 600;
        color: #0f172a;
    }}
    QPushButton[class="SmallBtn"]:hover {{
        background-color: #f8fafc;
        border-color: #94a3b8;
    }}

    QLabel {{
        color: #0f172a;
    }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}
    
    /* Indicator Styling for Settings & Maintenance Dialogs */
    {get_indicator_style(accent_color=COLORS['burnt_orange'], border_color='#cbd5e1', bg_color='#ffffff')}
    
    {get_scrollbar_style()}
    """


# Stylesheet for LoginDialog
def get_login_dialog_style():
    return f"""
    QDialog {{ 
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {COLORS['beige']}, stop:1 #d1bfae); 
    }}
    
    QLabel {{ 
        font-family: 'Inter', 'Segoe UI'; 
        color: {COLORS['brown_text']}; 
    }}
    
    #LoginTitle {{
        font-size: {scale(36)}px;
        font-weight: 900;
        color: {COLORS['brown_text']};
        letter-spacing: {scale(2)}px;
    }}
    
    #LoginSubtitle {{
        font-size: {scale(16)}px;
        font-weight: 500;
        color: {COLORS['light_text']};
    }}
    
    #ProfileGridContainer {{
        background-color: rgba(255, 255, 255, 0.3);
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(25)}px;
    }}
    
    QPushButton[class="ProfileGridButton"] {{
        background-color: rgba(255, 255, 255, 0.5);
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(12)}px;
        padding: {scale(12)}px;
        color: {COLORS['brown_text']};
        font-size: {scale(14)}px;
        font-weight: 700;
        text-align: center;
        min-width: {scale(160)}px;
    }}
    
    QPushButton[class="ProfileGridButton"]:hover {{
        background-color: rgba(255, 255, 255, 0.9);
        border-color: {COLORS['burnt_orange']};
        color: {COLORS['burnt_orange']};
    }}
    
    QPushButton[class="ProfileGridButton"]:pressed {{
        background-color: {COLORS['burnt_orange']};
        color: white;
    }}
    
    QPushButton {{
        background-color: rgba(255, 255, 255, 0.4);
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(20)}px;
        padding: {scale(8)}px {scale(16)}px;
        color: {COLORS['brown_text']};
        font-size: {scale(15)}px;
        font-weight: bold;
    }}
    
    QPushButton:hover {{
        background-color: rgba(255, 255, 255, 0.8);
        border-color: {COLORS['burnt_orange']};
    }}
    
    QPushButton#PrimaryAction {{
        background-color: {COLORS['burnt_orange']};
        color: white;
        border: none;
    }}
    
    QPushButton#PrimaryAction:hover {{
        background-color: #e67e22;
    }}
    
    #LangBtn_DE, #LangBtn_EN {{
        background-color: rgba(255, 255, 255, 0.3);
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['glass_border']};
        border-radius: {scale(10)}px;
        font-size: {scale(12)}px;
        font-weight: bold;
        padding: {scale(5)}px {scale(10)}px;
        min-width: {scale(45)}px;
        max-width: {scale(45)}px;
    }}
    
    #LangBtn_DE:checked, #LangBtn_EN:checked {{
        background-color: {COLORS['selection_soft_bg']};
        color: {COLORS['selection_soft_text']};
        border: 1.5px solid {COLORS['burnt_orange']};
    }}
    
    #LangBtn_DE:checked:hover, #LangBtn_EN:checked:hover {{
        background-color: {COLORS['selection_soft_hover_bg']};
    }}
    
    #LangBtn_DE:hover:!checked, #LangBtn_EN:hover:!checked {{
        background-color: rgba(255, 255, 255, 0.72);
        border: 1px solid rgba(211, 84, 0, 0.45);
    }}

    QCheckBox#AutoLoginCheckbox {{
        color: {COLORS['brown_text']};
        font-family: 'Inter', 'Segoe UI';
        font-size: {scale(14)}px;
        font-weight: bold;
    }}

    QCheckBox#AutoLoginCheckbox:hover {{
        color: {COLORS['burnt_orange']};
    }}
    
    QScrollArea {{
        border: none;
        background: transparent;
    }}
    
    QMenu {{
        background-color: {COLORS['beige']};
        color: {COLORS['brown_text']};
        border: 1px solid {COLORS['border']};
        border-radius: {scale(8)}px;
        padding: {scale(4)}px 0px;
    }}
    QMenu::item {{
        padding: {scale(8)}px {scale(20)}px;
        color: {COLORS['brown_text']};
        font-size: {scale(14)}px;
    }}
    QMenu::item:selected {{
        background-color: rgba(211, 84, 0, 0.15);
        color: {COLORS['burnt_orange']};
        border-radius: {scale(4)}px;
        margin: 0px {scale(4)}px;
    }}
    QMenu::separator {{
        height: 1px;
        background-color: rgba(62, 39, 35, 0.15);
        margin: {scale(4)}px {scale(8)}px;
    }}
    
    /* Global ToolTip Styling */
    {get_tooltip_style()}
    
    /* Indicator Styling */
    {get_indicator_style()}
    
    {get_scrollbar_style()}
"""
