from typing import Optional
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QComboBox, QSpinBox, QDoubleSpinBox,
    QSlider, QAbstractButton, QStyle, QStyleOptionSlider, QLabel, QProgressBar
)
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QPainter, QColor, QBrush
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, is_dark_mode


class NoWheelComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()

class NoWheelSpinBox(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()

class CenteredSpinBoxCell(QWidget):
    """Container widget that centers a spinbox in a table cell with padding, delegating value methods."""
    def __init__(self, spin: QSpinBox, parent=None):
        super().__init__(parent)
        self.spin = spin
        self.setStyleSheet("background: transparent;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(scale(8), scale(4), scale(8), scale(4))
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(spin)

    def value(self):
        return self.spin.value()

    def setValue(self, v):
        self.spin.setValue(v)

    def __getattr__(self, name):
        return getattr(self.spin, name)


class NoWheelDoubleSpinBox(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()

    def valueFromText(self, text: str) -> float:
        clean = text.replace('%', '').strip().replace(',', '.')
        try:
            return float(clean)
        except ValueError:
            return self.minimum()

    def textFromValue(self, value: float) -> str:
        if value == int(value):
            return str(int(value))
        return f"{value:.2f}".rstrip('0').rstrip('.')

class NoWheelSlider(QSlider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._click_dragging = False

    def wheelEvent(self, event):
        event.ignore()

    def _value_from_mouse_pos(self, pos) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self
        )
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self
        )
        if self.orientation() == Qt.Orientation.Horizontal:
            slider_length = handle.width()
            slider_min = groove.x()
            slider_max = groove.right() - slider_length + 1
            p = int(round(pos.x())) - slider_length // 2
        else:
            slider_length = handle.height()
            slider_min = groove.y()
            slider_max = groove.bottom() - slider_length + 1
            p = int(round(pos.y())) - slider_length // 2
        span = max(1, slider_max - slider_min)
        return QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), p - slider_min, span, opt.upsideDown
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self
            )
            if not handle.contains(event.position().toPoint()):
                self._click_dragging = True
                self.setSliderDown(True)
                val = self._value_from_mouse_pos(event.position())
                self.setSliderPosition(val)
                self.setValue(val)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._click_dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            val = self._value_from_mouse_pos(event.position())
            self.setSliderPosition(val)
            self.setValue(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._click_dragging and event.button() == Qt.MouseButton.LeftButton:
            self._click_dragging = False
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

class ToggleSwitch(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(scale(44), scale(24))
        
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        off_color = QColor("#3d4454") if is_dark_mode() else QColor("#cbd5e1")
        brush_color = QColor(COLORS["burnt_orange"]) if self.isChecked() else off_color
        painter.setBrush(QBrush(brush_color))
        painter.setPen(Qt.PenStyle.NoPen)
        
        rect = QRectF(0, 0, self.width(), self.height())
        radius = self.height() / 2.0
        painter.drawRoundedRect(rect, radius, radius)
        
        knob_color = QColor("#ffffff")
        painter.setBrush(QBrush(knob_color))
        
        margin = scale(3)
        knob_size = self.height() - (margin * 2)
        x = self.width() - knob_size - margin if self.isChecked() else margin
        knob_rect = QRectF(x, margin, knob_size, knob_size)
        painter.drawEllipse(knob_rect)


class DualModeCell(QWidget):
    """
    A table cell widget that can display either a text label or a progress bar.
    Used for the Analyse and Coverage columns during batch maintenance.
    """
    def __init__(self, initial_text: str = "-", parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(scale(6), scale(3), scale(6), scale(3))
        layout.setSpacing(0)

        self.label = QLabel(initial_text)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['bw_text']}; font-weight: 500;")

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress_bar.setFixedHeight(scale(20))
        self.progress_bar.hide()

        self._base_format = ""

        layout.addWidget(self.label)
        layout.addWidget(self.progress_bar)

    def show_text(self, text: str, tooltip: Optional[str] = None):
        self.progress_bar.hide()
        self._base_format = ""
        self.label.setText(text)
        self.label.show()
        if tooltip is not None:
            self.setToolTip(tooltip)
            self.label.setToolTip(tooltip)

    def show_progress(self, pct: int, tooltip: Optional[str] = None, format_str: Optional[str] = None):
        self.label.hide()
        self.progress_bar.setValue(max(0, min(100, pct)))
        self._base_format = format_str if format_str is not None else f"{pct}%"
        self.progress_bar.setFormat(self._base_format)
        self.progress_bar.show()
        if tooltip is not None:
            self.setToolTip(tooltip)
            self.progress_bar.setToolTip(tooltip)

    def update_heartbeat(self, dots_str: str):
        if not self.progress_bar.isHidden() and self._base_format:
            self.progress_bar.setFormat(f"{self._base_format} {dots_str}".strip())

    def update_loading_text(self, text: str):
        if not self.label.isHidden() and "Laden" in self.label.text():
            self.label.setText(text)

    def text(self) -> str:
        return self.label.text()
