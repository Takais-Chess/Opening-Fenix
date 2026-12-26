from PyQt6.QtCore import QDate, QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QSlider,
    QSpinBox,
)

from opening_fenix.creator.creator_window import CreatorWindow
from opening_fenix.gui.styles import install_global_no_wheel_filter


def _make_wheel_event(delta_y: int = -120) -> QWheelEvent:
    return QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_new_controls_ignore_wheel_by_default(qapp):
    """Plain Qt input controls ignore scroll wheel by default once global filter is installed."""
    install_global_no_wheel_filter(qapp)

    combo = QComboBox()
    combo.addItems(["A", "B", "C"])
    combo.setCurrentIndex(0)

    spin = QSpinBox()
    spin.setRange(0, 100)
    spin.setValue(10)

    dspin = QDoubleSpinBox()
    dspin.setRange(0.0, 10.0)
    dspin.setValue(2.0)

    date_edit = QDateEdit()
    initial_date = QDate(2025, 6, 15)
    date_edit.setDate(initial_date)

    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(50)

    for widget in (combo, spin, dspin, date_edit, slider):
        ev = _make_wheel_event()
        qapp.sendEvent(widget, ev)
        assert ev.isAccepted() is False, f"{type(widget).__name__} accepted wheel event"

    assert combo.currentIndex() == 0
    assert spin.value() == 10
    assert dspin.value() == 2.0
    assert date_edit.date() == initial_date
    assert slider.value() == 50


def test_allow_wheel_opt_in_permits_scroll_wheel(qapp):
    """Widgets that explicitly set allow_wheel=True still respond to the scroll wheel."""
    install_global_no_wheel_filter(qapp)

    combo = QComboBox()
    combo.addItems(["A", "B", "C"])
    combo.setCurrentIndex(0)
    combo.setProperty("allow_wheel", True)

    ev = _make_wheel_event(-120)
    qapp.sendEvent(combo, ev)
    assert ev.isAccepted() is True
    assert combo.currentIndex() == 1


def test_creator_window_wheel_policy(qapp, mock_user_dir, sample_repertoire):
    """Group 1 Creator engine/DB combos opt in; Groups 2/3 combos stay blocked."""
    win = CreatorWindow(sample_repertoire)
    win.show()
    qapp.processEvents()
    try:
        opted_in = [
            win.combo_depth,
            win.combo_threads,
            win.combo_hash,
            win.combo_lines,
            win.combo_lichess_cat,
            win.primary_db_card.combo_db,
        ]
        for combo in opted_in:
            assert combo.property("allow_wheel") is True
            while combo.count() < 2:
                combo.addItem(f"Item {combo.count()}")
            combo.setCurrentIndex(0)
            ev = _make_wheel_event(-120)
            qapp.sendEvent(combo, ev)
            assert ev.isAccepted() is True
            assert combo.currentIndex() == 1

        blocked = [
            win.combo_hub_variation,
            win.combo_hole_level,
            win.combo_transpos_depth,
        ]
        for combo in blocked:
            assert not combo.property("allow_wheel")
            while combo.count() < 2:
                combo.addItem(f"Item {combo.count()}")
            combo.setCurrentIndex(0)
            ev = _make_wheel_event(-120)
            qapp.sendEvent(combo, ev)
            assert ev.isAccepted() is False
            assert combo.currentIndex() == 0
    finally:
        win.close()
