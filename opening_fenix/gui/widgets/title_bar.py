from PyQt6.QtWidgets import QWidget, QHBoxLayout, QPushButton, QApplication
from PyQt6.QtCore import Qt, QPoint, QRect, QSize, QByteArray
from PyQt6.QtGui import QIcon, QPixmap, QPainter
from PyQt6.QtSvg import QSvgRenderer

from opening_fenix.core.translation import tr_ui
from opening_fenix.gui.display_utils import start_window_system_move
from opening_fenix.gui.styles import COLORS
from opening_fenix.gui.scaling import scale


def _create_subtle_bug_icon(color_hex: str, size_px: int = 16, stroke_opacity: float = 0.80) -> QIcon:
    """Creates a crisp HiDPI monochrome SVG bug icon for the subtle title-bar button."""
    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
         stroke="{color_hex}" stroke-opacity="{stroke_opacity}" stroke-width="1.9"
         stroke-linecap="round" stroke-linejoin="round">
        <path d="M8 2l1.88 1.88"/>
        <path d="M14.12 3.88L16 2"/>
        <path d="M9 7.13v-1a3.003 3.003 0 1 1 6 0v1"/>
        <path d="M12 20c-3.3 0-6-2.7-6-6v-3a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v3c0 3.3-2.7 6-6 6"/>
        <path d="M12 20v-9"/>
        <path d="M6.53 9C4.6 8.8 3 7.1 3 5"/>
        <path d="M6 13H2"/>
        <path d="M3 21c0-2.1 1.7-3.9 3.8-4"/>
        <path d="M20.97 5c0 2.1-1.6 3.8-3.5 4"/>
        <path d="M22 13h-4"/>
        <path d="M17.2 17c2.1.1 3.8 1.9 3.8 4"/>
    </svg>
    """.strip()
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px = max(14, scale(size_px))
    dpr = 2.0
    pm = QPixmap(int(px * dpr), int(px * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return QIcon(pm)


def _create_subtle_help_icon(color_hex: str, size_px: int = 16, stroke_opacity: float = 0.82) -> QIcon:
    """Creates a crisp HiDPI monochrome SVG '?' circle icon for the title-bar help button."""
    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
         stroke="{color_hex}" stroke-opacity="{stroke_opacity}" stroke-width="2.1"
         stroke-linecap="round" stroke-linejoin="round">
        <circle cx="12" cy="12" r="9.5"/>
        <path d="M9.1 9.1a3 3 0 0 1 5.8 1c0 1.9-2.9 2.3-2.9 4.1"/>
        <circle cx="12" cy="17.2" r="1.35" fill="{color_hex}" fill-opacity="{stroke_opacity}" stroke="none"/>
    </svg>
    """.strip()
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px = max(14, scale(size_px))
    dpr = 2.0
    pm = QPixmap(int(px * dpr), int(px * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return QIcon(pm)


class CustomTitleBar(QWidget):
    def __init__(self, parent=None, title="Opening Fenix", show_bug_report=True, show_help=True):
        super().__init__(parent)
        self.parent_window = parent
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(scale(10), 0, scale(10), 0)
        self.layout.setSpacing(scale(5))

        
        # We give the title bar a slightly darker beige or semi-transparent background later in QSS
        self.setObjectName("CustomTitleBar")
        self.setFixedHeight(scale(35))

        
        # Profile title label removed (Phase 7 top bar polish)
        
        self.layout.addStretch()
        
        btn_style = f"""
            QPushButton {{
                border: none;
                background: transparent;
                color: {COLORS['brown_text']};
                font-size: {scale(14)}px;
                font-weight: bold;
                border-radius: {scale(4)}px;
            }}

            QPushButton:hover {{
                background-color: rgba(200, 200, 200, 0.5);
            }}
        """
        
        self.btn_help = None
        if show_help:
            self.btn_help = QPushButton()
            self.btn_help.setObjectName("HelpTitleButton")
            self.btn_help.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.btn_help.setFixedSize(scale(28), scale(25))
            self.btn_help.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_help.setIcon(_create_subtle_help_icon(COLORS['brown_text'], 16))
            self.btn_help.setIconSize(QSize(scale(16), scale(16)))
            self.btn_help.setToolTip(
                tr_ui("title_bar.help_tooltip", "Anleitung & Nachschlagewerk (F1)")
            )
            self.btn_help.setStyleSheet(f"""
                QPushButton {{
                    border: none;
                    background: transparent;
                    border-radius: {scale(4)}px;
                    opacity: 0.6;
                }}
                QPushButton:hover {{
                    background-color: rgba(200, 200, 200, 0.45);
                }}
            """)
            self.btn_help.clicked.connect(self.open_help)
            self.layout.addWidget(self.btn_help, alignment=Qt.AlignmentFlag.AlignTop)

        self.btn_bug_report = None
        if show_bug_report:
            self.btn_bug_report = QPushButton()
            self.btn_bug_report.setObjectName("BugReportTitleButton")
            self.btn_bug_report.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.btn_bug_report.setFixedSize(scale(28), scale(25))
            self.btn_bug_report.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_bug_report.setIcon(_create_subtle_bug_icon(COLORS['brown_text'], 16))
            self.btn_bug_report.setIconSize(QSize(scale(16), scale(16)))
            self.btn_bug_report.setToolTip(
                tr_ui("title_bar.bug_report_tooltip", "Fehler melden / Diagnose exportieren")
            )
            self.btn_bug_report.setStyleSheet(f"""
                QPushButton {{
                    border: none;
                    background: transparent;
                    border-radius: {scale(4)}px;
                    opacity: 0.6;
                }}
                QPushButton:hover {{
                    background-color: rgba(200, 200, 200, 0.45);
                }}
            """)
            self.btn_bug_report.clicked.connect(self.open_bug_report)
            self.layout.addWidget(self.btn_bug_report, alignment=Qt.AlignmentFlag.AlignTop)

        self.btn_minimize = QPushButton("—")
        self.btn_minimize.setObjectName("MinimizeButton")
        self.btn_minimize.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_minimize.setFixedSize(scale(40), scale(25))
        self.btn_minimize.setStyleSheet(btn_style)

        self.btn_minimize.clicked.connect(self.minimize_window)
        self.layout.addWidget(self.btn_minimize, alignment=Qt.AlignmentFlag.AlignTop)
        
        self.btn_maximize = QPushButton("🗖")
        self.btn_maximize.setObjectName("MaximizeButton")
        self.btn_maximize.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_maximize.setFixedSize(scale(40), scale(25))
        self.btn_maximize.setStyleSheet(btn_style)

        self.btn_maximize.clicked.connect(self.maximize_window)
        self.layout.addWidget(self.btn_maximize, alignment=Qt.AlignmentFlag.AlignTop)
        
        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("CloseButton")
        self.btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_close.setFixedSize(scale(40), scale(25))
        self.btn_close.setStyleSheet(btn_style + f"QPushButton:hover {{ background-color: {COLORS['burnt_orange']}; color: white; }}")

        self.btn_close.clicked.connect(self.close_window)
        self.layout.addWidget(self.btn_close, alignment=Qt.AlignmentFlag.AlignTop)
        
        self.start_pos = None
        self.press_pos = None
        self._drag_offset = None
        self.is_dragging = False

    def showEvent(self, event):
        super().showEvent(event)
        self.update_maximize_button()

    def update_maximize_button(self):
        if self.parent_window and hasattr(self, 'btn_maximize'):
            if self.parent_window.isMaximized():
                self.btn_maximize.setText("🗗")
            else:
                self.btn_maximize.setText("🗖")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.start_pos = event.globalPosition().toPoint()
            self.press_pos = event.position().toPoint()
            if self.parent_window is not None:
                self._drag_offset = self.start_pos - self.parent_window.frameGeometry().topLeft()
            else:
                self._drag_offset = None
            self.is_dragging = True

    def mouseMoveEvent(self, event):
        if not self.is_dragging or self.start_pos is None or self.parent_window is None:
            return

        current_global = event.globalPosition().toPoint()
        drag_threshold = max(4, QApplication.startDragDistance())
        if (current_global - self.start_pos).manhattanLength() < drag_threshold:
            return

        # If maximized, restore once dragged past threshold and hand off to native move
        if self.parent_window.isMaximized():
            screen = QApplication.screenAt(current_global) or self.parent_window.screen()
            screen_avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)

            grab_ratio = 0.5
            if self.width() > 0 and self.press_pos is not None:
                grab_ratio = max(0.0, min(1.0, self.press_pos.x() / self.width()))

            self.parent_window.showNormal()

            target_w = min(scale(1400), max(800, screen_avail.width() - scale(100)))
            target_h = min(scale(900), max(600, screen_avail.height() - scale(100)))

            click_y_offset = self.press_pos.y() if self.press_pos else scale(15)
            new_x = int(current_global.x() - grab_ratio * target_w)
            new_y = int(current_global.y() - click_y_offset)

            # Keep title bar reachable inside the active screen vertically while preserving grab anchor
            new_x = max(screen_avail.left(), min(new_x, screen_avail.right() - target_w + 1))
            new_y = max(screen_avail.top(), min(new_y, screen_avail.bottom() - target_h + 1))

            self.parent_window.setGeometry(new_x, new_y, target_w, target_h)
            self._drag_offset = current_global - QPoint(new_x, new_y)
            self.start_pos = current_global
            self.update_maximize_button()

            if start_window_system_move(self.parent_window):
                self.is_dragging = False
                self.start_pos = None
                self.press_pos = None
                self._drag_offset = None
            return

        # Hand off normal dragging to OS-native window move (handles multi-monitor seams,
        # mixed resolutions/DPI scaling, and Windows Aero Snap without cursor drift or jumps).
        if start_window_system_move(self.parent_window):
            self.is_dragging = False
            self.start_pos = None
            self.press_pos = None
            self._drag_offset = None
            return

        # Fallback if OS native move is unavailable (e.g., headless tests)
        if self._drag_offset is not None:
            self.parent_window.move(current_global - self._drag_offset)
        else:
            delta = current_global - self.start_pos
            self.parent_window.move(self.parent_window.pos() + delta)
        self.start_pos = current_global

    def mouseReleaseEvent(self, event):
        self.start_pos = None
        self.press_pos = None
        self._drag_offset = None
        self.is_dragging = False
        
    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.maximize_window()

    def minimize_window(self):
        if self.parent_window:
            self.parent_window.showMinimized()

    def maximize_window(self):
        if self.parent_window:
            if self.parent_window.isMaximized():
                current_screen = QApplication.screenAt(self.parent_window.geometry().center()) or self.parent_window.screen()
                screen_avail = current_screen.availableGeometry() if current_screen else None

                self.parent_window.showNormal()

                # Prevent multi-monitor teleporting back to primary monitor
                if screen_avail and not screen_avail.contains(self.parent_window.geometry().center()):
                    target_w = min(scale(1400), max(800, screen_avail.width() - scale(100)))
                    target_h = min(scale(900), max(600, screen_avail.height() - scale(100)))
                    new_x = screen_avail.left() + (screen_avail.width() - target_w) // 2
                    new_y = screen_avail.top() + (screen_avail.height() - target_h) // 2
                    self.parent_window.setGeometry(new_x, new_y, target_w, target_h)

                self.update_maximize_button()
            else:
                self.parent_window.showMaximized()
                self.update_maximize_button()

    def open_help(self):
        from opening_fenix.gui.dialogs.help_dialog import open_help_handbook
        open_help_handbook(self.parent_window or self)

    def open_bug_report(self):
        from opening_fenix.gui.dialogs.bug_report_dialog import BugReportDialog
        dlg = BugReportDialog(self.parent_window or self)
        dlg.exec()

    def close_window(self):
        if self.parent_window:
            self.parent_window.close()
