import sys
import math
import time
import ctypes
import gc
import chess

def _set_winmm_timer_period(enable: bool) -> None:
    """Acquires or releases 1ms Windows kernel timer resolution strictly around active animations."""
    if sys.platform != "win32":
        return
    try:
        if enable:
            ctypes.windll.winmm.timeBeginPeriod(1)
        else:
            ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass

from PyQt6.QtWidgets import QWidget, QSizePolicy
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QPixmap, QFont, QPainterPath, QRegion, QCursor, QMouseEvent, QGuiApplication
from PyQt6.QtCore import Qt, QEvent, QRect, QRectF, pyqtSignal, QPoint, QTimer, QPointF, QVariantAnimation, QEasingCurve
from opening_fenix.core.logger import logger
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.piece_set_manager import (
    DEFAULT_PIECE_SET,
    load_piece_set_assets,
    bake_piece_pixmaps,
    clamp_piece_scale,
)

# Fast O(1) lookup table for piece pixmap keys (avoids string allocations in 144Hz animation paint loop)
PIECE_KEY_MAP = {}
for _pt in range(1, 7):
    _sym = chess.PIECE_SYMBOLS[_pt].upper()
    PIECE_KEY_MAP[(_pt, True)] = f"w{_sym}"
    PIECE_KEY_MAP[(_pt, False)] = f"b{_sym}"


def normalize_text_encoding(text: str) -> str:
    """Repairs recursive CP1252/latin1 double/triple encoding mojibake (e.g. GrÃ¼n -> Grün)."""
    if not isinstance(text, str):
        return text
    for _ in range(3):
        try:
            fixed = text.encode("cp1252").decode("utf-8")
            if fixed != text:
                text = fixed
            else:
                break
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                fixed = text.encode("latin1").decode("utf-8")
                if fixed != text:
                    text = fixed
                else:
                    break
            except (UnicodeEncodeError, UnicodeDecodeError):
                break
    return text


CUSTOM_THEME_KEY = "Benutzerdefiniert"
CUSTOM_HIGHLIGHT_KEY = "Benutzerdefiniert"

THEMES = {
    "Dunkel (Modern)": (QColor("#71717a"), QColor("#3f3f46")),
    "Grün": (QColor(240, 217, 181), QColor(118, 150, 86)),
    "Braun (Klassisch)": (QColor(240, 217, 181), QColor(181, 136, 99)),
    "Blau (Turnier)": (QColor(232, 235, 239), QColor(125, 135, 150)),
    "Grau (Neutral)": (QColor(240, 240, 240), QColor(160, 160, 160)),
    "Icy Sea": (QColor(211, 220, 227), QColor(108, 166, 192)),
    "Walnuss (Holz)": (QColor("#EAD7C0"), QColor("#8B5A2B")),
    "Smaragd": (QColor("#ECFDF5"), QColor("#059669")),
    "Koralle": (QColor("#FFE4E1"), QColor("#CD5C5C")),
    "Amethyst": (QColor("#F3E8FF"), QColor("#7E22CE")),
    "Schiefer": (QColor("#CBD5E1"), QColor("#475569")),
    "Mitternacht": (QColor("#94A3B8"), QColor("#1E293B")),
    CUSTOM_THEME_KEY: (QColor("#F0D9B5"), QColor("#B58863")),
}

THEME_FALLBACKS = {
    "Dark (Modern)": "Dunkel (Modern)",
    "Grün (Lichess)": "Grün",
    "Green (Lichess)": "Grün",
    "Green": "Grün",
    "Brown (Classic)": "Braun (Klassisch)",
    "Blue (Tournament)": "Blau (Turnier)",
    "Grey (Neutral)": "Grau (Neutral)",
    "Walnut (Wood)": "Walnuss (Holz)",
    "Emerald": "Smaragd",
    "Coral": "Koralle",
    "Amethyst": "Amethyst",
    "Slate": "Schiefer",
    "Midnight": "Mitternacht",
    "Custom": CUSTOM_THEME_KEY,
    "Custom...": CUSTOM_THEME_KEY,
    "Benutzerdefiniert…": CUSTOM_THEME_KEY,
    "GrÃ¼n": "Grün",
    "Gr\u00c3\u0192\u00c2\u00bcn": "Grün",
    "Gr\u00c3\u00bcn": "Grün",
}

HIGHLIGHT_COLORS = {
    "Gelb (Standard)": QColor(255, 255, 0, 100),
    "Grün": QColor(34, 197, 94, 110),
    "Blau": QColor(59, 130, 246, 110),
    "Orange": QColor(249, 115, 22, 110),
    "Burnt Orange": QColor(245, 158, 11, 110),
    "Rot": QColor(239, 68, 68, 110),
    "Lila": QColor(168, 85, 247, 110),
    "Türkis": QColor(6, 182, 212, 110),
    CUSTOM_HIGHLIGHT_KEY: QColor(255, 255, 0, 100),
}

HIGHLIGHT_COLOR_FALLBACKS = {
    "Yellow (Default)": "Gelb (Standard)",
    "Yellow": "Gelb (Standard)",
    "Green": "Grün",
    "Blue": "Blau",
    "Orange": "Orange",
    "Burnt Orange": "Burnt Orange",
    "Amber": "Burnt Orange",
    "Bernstein": "Burnt Orange",
    "Rostorange": "Burnt Orange",
    "Red": "Rot",
    "Purple": "Lila",
    "Turquoise": "Türkis",
    "Cyan": "Türkis",
    "Custom": CUSTOM_HIGHLIGHT_KEY,
    "Custom...": CUSTOM_HIGHLIGHT_KEY,
    "Benutzerdefiniert…": CUSTOM_HIGHLIGHT_KEY,
    "GrÃ¼n": "Grün",
    "Gr\u00c3\u0192\u00c2\u00bcn": "Grün",
    "Gr\u00c3\u00bcn": "Grün",
    "TÃ¼rkis": "Türkis",
    "T\u00c3\u0192\u00c2\u00bcrkis": "Türkis",
    "T\u00c3\u00bcrkis": "Türkis",
}


def resolve_board_theme_colors(
    theme_name,
    custom_light=None,
    custom_dark=None,
    custom_themes=None,
):
    """Resolves (light_qcolor, dark_qcolor) for built-in, custom, or user-saved board themes."""
    resolved = normalize_text_encoding(theme_name) if isinstance(theme_name, str) else theme_name
    if resolved in THEME_FALLBACKS:
        resolved = THEME_FALLBACKS[resolved]

    if resolved == CUSTOM_THEME_KEY:
        default_l, default_d = THEMES[CUSTOM_THEME_KEY]
        lc = QColor(str(custom_light)) if custom_light else QColor(default_l)
        dc = QColor(str(custom_dark)) if custom_dark else QColor(default_d)
        return (lc if lc.isValid() else QColor(default_l), dc if dc.isValid() else QColor(default_d))

    if isinstance(resolved, str) and resolved.startswith("user:"):
        preset_name = resolved[5:]
        if isinstance(custom_themes, dict) and preset_name in custom_themes:
            entry = custom_themes.get(preset_name)
            if isinstance(entry, dict):
                lc = QColor(str(entry.get("light", "")))
                dc = QColor(str(entry.get("dark", "")))
                if lc.isValid() and dc.isValid():
                    return lc, dc
            elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
                lc = QColor(str(entry[0]))
                dc = QColor(str(entry[1]))
                if lc.isValid() and dc.isValid():
                    return lc, dc
        return QColor(THEMES["Braun (Klassisch)"][0]), QColor(THEMES["Braun (Klassisch)"][1])

    if resolved in THEMES:
        return QColor(THEMES[resolved][0]), QColor(THEMES[resolved][1])

    return QColor(THEMES["Braun (Klassisch)"][0]), QColor(THEMES["Braun (Klassisch)"][1])


def resolve_highlight_qcolor(
    color_name_or_color,
    custom_hex=None,
    custom_opacity_pct=None,
) -> QColor:
    """Resolves a move-highlight QColor from preset key, fallback, QColor, or custom hex + opacity."""
    if isinstance(color_name_or_color, QColor):
        return color_name_or_color
    name = normalize_text_encoding(color_name_or_color) if isinstance(color_name_or_color, str) else color_name_or_color
    if name in HIGHLIGHT_COLOR_FALLBACKS:
        name = HIGHLIGHT_COLOR_FALLBACKS[name]
    if name == CUSTOM_HIGHLIGHT_KEY:
        if custom_hex is None and custom_opacity_pct is None:
            return QColor(HIGHLIGHT_COLORS[CUSTOM_HIGHLIGHT_KEY])
        base = QColor(str(custom_hex)) if custom_hex else QColor("#FFFF00")
        if not base.isValid():
            base = QColor("#FFFF00")
        op = 39 if custom_opacity_pct is None else max(10, min(95, int(custom_opacity_pct)))
        return QColor(base.red(), base.green(), base.blue(), int(round(255 * op / 100.0)))
    if name in HIGHLIGHT_COLORS:
        return QColor(HIGHLIGHT_COLORS[name])
    if isinstance(name, str) and name.startswith("#"):
        c = QColor(name)
        if c.isValid():
            return c
    return QColor(HIGHLIGHT_COLORS["Gelb (Standard)"])

# ChessBase standard arrow and highlight colors (Modern Opening Fenix palette)
USER_ARROW_COLORS = {
    "green": QColor(34, 197, 94, 210),   # Default RMB
    "red": QColor(239, 68, 68, 210),     # Alt + RMB
    "yellow": QColor(245, 158, 11, 220), # Ctrl + RMB
    "blue": QColor(59, 130, 246, 210),   # Shift + RMB
    "orange": QColor(249, 115, 22, 210), # Ctrl+Alt / Shift+Alt + RMB
}

USER_HIGHLIGHT_COLORS = {
    "green": QColor(34, 197, 94, 220),
    "red": QColor(239, 68, 68, 220),
    "yellow": QColor(245, 158, 11, 230),
    "blue": QColor(59, 130, 246, 220),
    "orange": QColor(249, 115, 22, 220),
}

# Semantic PGN [%cal]/[%csl] palettes preserving G/R/Y/B/O meanings across chess software standards
DRAWING_PALETTES = {
    "modern": {
        "green": "#22C55E",
        "red": "#EF4444",
        "yellow": "#F59E0B",
        "blue": "#3B82F6",
        "orange": "#F97316",
    },
    "lichess": {
        "green": "#15781B",
        "red": "#882020",
        "yellow": "#E68F00",
        "blue": "#003088",
        "orange": "#D97706",
    },
    "chessbase": {
        "green": "#16A34A",
        "red": "#DC2626",
        "yellow": "#EAB308",
        "blue": "#2563EB",
        "orange": "#EA580C",
    },
    "colorblind": {
        "green": "#009E73",
        "red": "#D55E00",
        "yellow": "#E69F00",
        "blue": "#0072B2",
        "orange": "#CC79A7",
    },
}

DRAWING_THICKNESS_FACTORS = {
    "slim": 0.78,
    "standard": 1.0,
    "bold": 1.24,
}

DRAWING_THICKNESS_PRESET_SLIDER = {
    "slim": 25,
    "standard": 50,
    "bold": 75,
}


def normalize_drawing_thickness_slider(value) -> int:
    """Normalizes int (0-100) or legacy string ('slim'/'standard'/'bold') into slider value 0-100."""
    if isinstance(value, str):
        if value in DRAWING_THICKNESS_PRESET_SLIDER:
            return DRAWING_THICKNESS_PRESET_SLIDER[value]
        try:
            return max(0, min(100, int(float(value))))
        except (TypeError, ValueError):
            return 50
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return 50


def drawing_thickness_to_scale(value) -> float:
    """Maps thickness slider (0-100, center=50) via a non-linear curve (fine control near 50, faster at extremes)."""
    slider_val = normalize_drawing_thickness_slider(value)
    t = (slider_val - 50.0) / 50.0  # [-1.0, +1.0]
    curved = 0.65 * t + 0.35 * (t ** 3)
    return float(2.0 ** (0.65 * curved))  # ~0.64x at 0, 1.00x at 50, ~1.57x at 100

# Centralized drawing keybinding definitions (re-exported from core.keybindings)
from opening_fenix.core.keybindings import (  # noqa: E402, F401
    DEFAULT_DRAWING_KEYBINDINGS,
    get_drawing_keybindings,
    format_drawing_shortcut,
    resolve_drawing_color_for_modifiers,
)


ARROW_STYLE_CHOICES = ("lichess", "chessbase", "chevron", "hollow")


def build_arrow_path(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    square_size: float,
    thickness_scale: float = 1.0,
    style: str = "lichess",
):
    """Builds a single seamless QPainterPath arrow in the requested style:
    - 'lichess' (default): uniform shaft, rounded tail cap, broad triangular head
    - 'chessbase': tapered shaft, flat offset tail, crisp narrower head
    - 'chevron': sleek shaft, rounded tail cap, swept-back barbed arrowhead
    - 'hollow': lichess geometry rendered as an outline by paint_styled_arrow()
    """
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    if length <= 0:
        return None

    st = style if style in ARROW_STYLE_CHOICES else "lichess"
    angle = math.atan2(dy, dx)
    angle_deg = math.degrees(angle)
    ux, uy = math.cos(angle), math.sin(angle)
    px, py = -uy, ux
    t_scale = max(0.55, min(1.75, float(thickness_scale)))

    if st == "chessbase":
        start_off = min(square_size * 0.18, length * 0.2)
        tip_off = min(square_size * 0.08, length * 0.1)
        sx, sy = x1 + ux * start_off, y1 + uy * start_off
        tx, ty = x2 - ux * tip_off, y2 - uy * tip_off
        eff_len = max(1.0, math.hypot(tx - sx, ty - sy))
        head_len = min(square_size * 0.38 * (0.75 + 0.25 * t_scale), eff_len * 0.48)
        head_half = (square_size * 0.38 * (0.4 + 0.6 * t_scale)) / 2.0
        sh_start_half = (square_size * 0.11 * t_scale) / 2.0
        sh_end_half = (square_size * 0.155 * t_scale) / 2.0
        hb_x, hb_y = tx - ux * head_len, ty - uy * head_len
        if (hb_x - sx) * ux + (hb_y - sy) * uy < 0:
            hb_x, hb_y = sx, sy

        path = QPainterPath()
        path.moveTo(sx + px * sh_start_half, sy + py * sh_start_half)
        path.lineTo(hb_x + px * sh_end_half, hb_y + py * sh_end_half)
        path.lineTo(hb_x + px * head_half, hb_y + py * head_half)
        path.lineTo(tx, ty)
        path.lineTo(hb_x - px * head_half, hb_y - py * head_half)
        path.lineTo(hb_x - px * sh_end_half, hb_y - py * sh_end_half)
        path.lineTo(sx - px * sh_start_half, sy - py * sh_start_half)
        path.closeSubpath()
        return path

    if st == "chevron":
        shaft_half = (square_size * 0.13 * t_scale) / 2.0
        head_half = (square_size * 0.48 * (0.38 + 0.62 * t_scale)) / 2.0
        head_len = min(square_size * 0.46 * (0.55 + 0.45 * t_scale), length * 0.55)
        notch_pull = min(head_len * 0.28, square_size * 0.12)
        start_off = min(square_size * 0.05, length * 0.07)
        sx, sy = x1 + ux * start_off, y1 + uy * start_off
        tx, ty = x2, y2
        tip_base_x = tx - ux * head_len
        tip_base_y = ty - uy * head_len
        if (tip_base_x - sx) * ux + (tip_base_y - sy) * uy < 0:
            tip_base_x, tip_base_y = sx, sy
        notch_x = tip_base_x + ux * notch_pull
        notch_y = tip_base_y + uy * notch_pull

        path = QPainterPath()
        path.moveTo(sx + px * shaft_half, sy + py * shaft_half)
        path.lineTo(notch_x + px * shaft_half, notch_y + py * shaft_half)
        path.lineTo(tip_base_x + px * head_half, tip_base_y + py * head_half)
        path.lineTo(tx, ty)
        path.lineTo(tip_base_x - px * head_half, tip_base_y - py * head_half)
        path.lineTo(notch_x - px * shaft_half, notch_y - py * shaft_half)
        path.lineTo(sx - px * shaft_half, sy - py * shaft_half)
        cap_rect = QRectF(sx - shaft_half, sy - shaft_half, shaft_half * 2.0, shaft_half * 2.0)
        path.arcTo(cap_rect, 90.0 - angle_deg, 180.0)
        path.closeSubpath()
        return path

    # Default: 'lichess' (and 'hollow' outline geometry)
    shaft_half = (square_size * 0.156 * t_scale) / 2.0
    head_half = (square_size * 0.52 * (0.35 + 0.65 * t_scale)) / 2.0
    head_len = min(square_size * 0.45 * (0.5 + 0.5 * t_scale), length * 0.52)

    start_offset = min(square_size * 0.04, length * 0.06)
    sx = x1 + ux * start_offset
    sy = y1 + uy * start_offset
    tx, ty = x2, y2

    hb_x = tx - ux * head_len
    hb_y = ty - uy * head_len

    # Ensure head base never passes behind tail center on very short arrows
    if (hb_x - sx) * ux + (hb_y - sy) * uy < 0:
        hb_x, hb_y = sx, sy

    path = QPainterPath()
    path.moveTo(sx + px * shaft_half, sy + py * shaft_half)
    path.lineTo(hb_x + px * shaft_half, hb_y + py * shaft_half)
    path.lineTo(hb_x + px * head_half, hb_y + py * head_half)
    path.lineTo(tx, ty)
    path.lineTo(hb_x - px * head_half, hb_y - py * head_half)
    path.lineTo(hb_x - px * shaft_half, hb_y - py * shaft_half)
    path.lineTo(sx - px * shaft_half, sy - py * shaft_half)

    # Semicircular rounded tail cap from left edge back around tail to right edge
    cap_rect = QRectF(sx - shaft_half, sy - shaft_half, shaft_half * 2.0, shaft_half * 2.0)
    path.arcTo(cap_rect, 90.0 - angle_deg, 180.0)
    path.closeSubpath()
    return path


def build_lichess_arrow_path(x1: float, y1: float, x2: float, y2: float, square_size: float, thickness_scale: float = 1.0):
    """Backwards-compatible wrapper returning the default Lichess arrow path."""
    return build_arrow_path(x1, y1, x2, y2, square_size, thickness_scale=thickness_scale, style="lichess")


CREATOR_MOVE_ARROW_PRIO_MODES = ("uniform", "opacity", "thickness", "both")


def compute_creator_move_arrow_visuals(
    prio_ratio: float,
    base_opacity: int = 87,
    base_thickness: int = 50,
    prio_mode: str = "opacity",
    opacity_strength: int = 80,
    thickness_strength: int = 55,
) -> tuple:
    """Computes (effective_opacity_pct, effective_thickness_scale) for a Creator move arrow.

    prio_ratio is in [0.0, 1.0] where 1.0 is the highest pos. prio move in the position
    (computed from actual percentage ratios, not rank order).
    """
    r = max(0.0, min(1.0, float(prio_ratio)))
    op = max(10, min(100, int(base_opacity)))
    base_t_scale = drawing_thickness_to_scale(base_thickness)
    mode = str(prio_mode) if str(prio_mode) in CREATOR_MOVE_ARROW_PRIO_MODES else "opacity"

    if mode == "uniform":
        return op, base_t_scale

    weight = r ** 0.65
    eff_op = op
    eff_t_scale = base_t_scale

    if mode in ("opacity", "both"):
        op_str = max(10, min(100, int(opacity_strength))) / 100.0
        drop_frac = 0.85 * op_str
        min_op = max(10.0, op * (1.0 - drop_frac))
        eff_op = max(10, min(100, int(round(min_op + (op - min_op) * weight))))

    if mode in ("thickness", "both"):
        thk_str = max(10, min(100, int(thickness_strength))) / 100.0
        min_ratio = max(0.30, 1.0 - 0.70 * thk_str)
        eff_t_scale = base_t_scale * (min_ratio + (1.0 - min_ratio) * weight)

    return eff_op, eff_t_scale


def paint_styled_arrow(
    painter: QPainter,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    color: QColor,
    square_size: float,
    thickness_scale: float = 1.0,
    style: str = "lichess",
    white_outline: bool = False,
    white_outline_width: int = 100,
):
    """Draws a styled arrow path with optional white contrast halo (shared by board and previews)."""
    st = style if style in ARROW_STYLE_CHOICES else "lichess"
    arrow_path = build_arrow_path(x1, y1, x2, y2, square_size, thickness_scale=thickness_scale, style=st)
    if arrow_path is None:
        return

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if white_outline:
        try:
            outline_scale = max(0.15, min(3.0, float(white_outline_width) / 100.0))
        except (TypeError, ValueError):
            outline_scale = 1.0
        halo_alpha = min(240, max(30, int(round(color.alpha() * 1.05))))
        base_halo_w = max(3.0, scale(3.8)) if st != "hollow" else max(4.2, square_size * 0.085)
        halo_w = max(0.8, base_halo_w * outline_scale)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, halo_alpha), halo_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(arrow_path)

    if st == "hollow":
        stroke_w = max(2.0, square_size * 0.044 * max(0.7, min(1.4, float(thickness_scale))))
        tint = QColor(color.red(), color.green(), color.blue(), max(12, int(round(color.alpha() * 0.14))))
        painter.setBrush(tint)
        painter.setPen(QPen(color, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(arrow_path)
    else:
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPath(arrow_path)

    painter.restore()


def resolve_drawing_palette_color(color_key_or_qcolor, palette_name: str = "modern", opacity_pct: int = 82, custom_colors=None) -> QColor:
    """Maps a drawing color name or QColor through the active palette (or custom dict) and opacity (0-100)."""
    if palette_name == "custom" and isinstance(custom_colors, dict):
        palette = dict(DRAWING_PALETTES["modern"])
        for k, v in custom_colors.items():
            if k in palette and QColor(str(v)).isValid():
                palette[k] = str(v)
    else:
        palette = DRAWING_PALETTES.get(palette_name, DRAWING_PALETTES["modern"])
    if isinstance(color_key_or_qcolor, str):
        hex_val = palette.get(color_key_or_qcolor.lower(), palette["green"])
        base = QColor(hex_val)
    elif isinstance(color_key_or_qcolor, QColor):
        # Identify semantic slot from standard USER_*_COLORS so palette switching recolors existing drawings live
        matched_key = None
        rgb = color_key_or_qcolor.rgb()
        for k, ref in USER_ARROW_COLORS.items():
            if ref.rgb() == rgb:
                matched_key = k
                break
        if matched_key is None:
            for pal in DRAWING_PALETTES.values():
                for k, hv in pal.items():
                    if QColor(hv).rgb() == rgb:
                        matched_key = k
                        break
                if matched_key:
                    break
        base = QColor(palette[matched_key]) if matched_key and matched_key in palette else QColor(color_key_or_qcolor)
    else:
        base = QColor(palette["green"])
    alpha = int(round(255 * max(0, min(100, int(opacity_pct))) / 100.0))
    return QColor(base.red(), base.green(), base.blue(), alpha)


class _PromotionPieceHandle:
    """Lightweight handle for a promotion slot (preserves .click() / .geometry() API without child QPushButtons)."""

    def __init__(self, popup: "PromotionPickerPopup", piece_type: int, index: int):
        self._popup = popup
        self.piece_type = piece_type
        self.index = index

    def click(self):
        self._popup._pick(self.piece_type)

    def geometry(self) -> QRect:
        return self._popup._slot_rect(self.index)

    def rect(self) -> QRect:
        s = self._popup._btn_size
        return QRect(0, 0, s, s)

    def underMouse(self) -> bool:
        return self._popup._hovered_index == self.index


class PromotionPickerPopup(QWidget):
    """
    Floating promotion piece chooser anchored directly over the target promotion square.

    Implemented as a single custom-painted popup widget (like QMenu) with direct mouse/hover
    tracking and pre-baked native-DPR slot pixmaps. Avoiding child QPushButtons and QSS :hover
    eliminates Qt6/Windows Qt::Popup capture + fractional-DPI hover stickiness and cuts paint
    events by 3x.
    """
    promotion_selected = pyqtSignal(int)

    def __init__(self, board_widget, color: bool, square_size: float, expand_upward: bool = False):
        super().__init__(board_widget, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("PromotionPickerPopup")

        self._btn_size = max(36, int(round(square_size)))
        self._margin = max(2, scale(2))
        self._radius = scale(8)
        self._slot_radius = scale(6)
        self._icon_dim = max(28, int(self._btn_size * 0.86))

        self._pieces = [chess.QUEEN, chess.KNIGHT, chess.ROOK, chess.BISHOP]
        if expand_upward:
            self._pieces = list(reversed(self._pieces))

        self._hovered_index = -1
        self._pressed_index = None

        self._bg_color = QColor(255, 252, 247)
        self._border_color = QColor("#b58863")
        self._hover_color = QColor(217, 119, 6, 56)
        self._pressed_color = QColor(217, 119, 6, 48)
        self._fallback_text_color = QColor("#3e2723")

        # Pre-bake normal and hovered slot pixmaps once at native DPR for O(1) 1:1 blits
        dpr = max(1.0, float(board_widget.devicePixelRatioF()))
        phys_s = max(1, int(round(self._btn_size * dpr)))
        pad = (self._btn_size - self._icon_dim) / 2.0
        icon_rect = QRectF(pad, pad, self._icon_dim, self._icon_dim)
        slot_rect_f = QRectF(0.0, 0.0, float(self._btn_size), float(self._btn_size))
        fallback_font = QFont("Segoe UI", max(12, int(self._btn_size * 0.42)), QFont.Weight.Bold)

        self._normal_slots = []
        self._hover_slots = []

        for pt in self._pieces:
            key = PIECE_KEY_MAP.get((pt, color))
            pm = board_widget.piece_pixmaps.get(key) if key else None
            has_pm = pm is not None and not pm.isNull()
            pm_src_rect = QRectF(pm.rect()) if has_pm else QRectF()
            sym = chess.PIECE_SYMBOLS[pt].upper()

            for tint, target_list in (
                (None, self._normal_slots),
                (self._hover_color, self._hover_slots),
            ):
                slot_pm = QPixmap(phys_s, phys_s)
                slot_pm.setDevicePixelRatio(dpr)
                slot_pm.fill(self._bg_color)
                p = QPainter(slot_pm)
                if tint is not None:
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(tint)
                    p.drawRoundedRect(slot_rect_f, self._slot_radius, self._slot_radius)
                if has_pm:
                    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    p.drawPixmap(icon_rect, pm, pm_src_rect)
                else:
                    p.setFont(fallback_font)
                    p.setPen(self._fallback_text_color)
                    p.drawText(slot_rect_f, Qt.AlignmentFlag.AlignCenter, sym)
                p.end()
                target_list.append(slot_pm)

        self.piece_buttons = {
            pt: _PromotionPieceHandle(self, pt, idx)
            for idx, pt in enumerate(self._pieces)
        }

        total_w = self._btn_size + 2 * self._margin
        total_h = self._btn_size * len(self._pieces) + 2 * self._margin
        self.setFixedSize(total_w, total_h)

        # Crisp rounded popup silhouette without costly Win32 translucent alpha compositing
        mask_path = QPainterPath()
        mask_path.addRoundedRect(QRectF(0.0, 0.0, float(total_w), float(total_h)), self._radius, self._radius)
        self.setMask(QRegion(mask_path.toFillPolygon().toPolygon()))

    def _slot_rect(self, idx: int) -> QRect:
        return QRect(self._margin, self._margin + idx * self._btn_size, self._btn_size, self._btn_size)

    def _index_at(self, pos: QPointF) -> int:
        x = pos.x() - self._margin
        y = pos.y() - self._margin
        if 0.0 <= x < self._btn_size and 0.0 <= y < self._btn_size * len(self._pieces):
            idx = int(y // self._btn_size)
            if 0 <= idx < len(self._pieces):
                return idx
        return -1

    def _update_slots(self, *indices: int):
        dirty = QRect()
        n = len(self._pieces)
        for idx in indices:
            if idx is not None and 0 <= idx < n:
                dirty = dirty.united(self._slot_rect(idx))
        if not dirty.isNull():
            self.update(dirty)

    def _set_hovered_index(self, idx: int):
        if idx == self._hovered_index:
            return
        old = self._hovered_index
        self._hovered_index = idx
        self._update_slots(old, idx)

    def _pick(self, piece_type: int):
        self.promotion_selected.emit(piece_type)
        self.close()

    def showEvent(self, event):
        super().showEvent(event)
        # Immediately highlight the piece under the cursor without waiting for a mouse move
        local_pos = self.mapFromGlobal(QCursor.pos())
        self._set_hovered_index(self._index_at(QPointF(local_pos)))

    def event(self, ev):
        etype = ev.type()
        if etype in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove):
            self._set_hovered_index(self._index_at(ev.position()))
            return True
        if etype == QEvent.Type.HoverLeave:
            self._set_hovered_index(-1)
            return True
        return super().event(ev)

    def mouseMoveEvent(self, event):
        self._set_hovered_index(self._index_at(event.position()))
        event.accept()

    def leaveEvent(self, event):
        self._set_hovered_index(-1)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(pos)
            if idx != -1:
                old_pressed = self._pressed_index
                self._pressed_index = idx
                self._set_hovered_index(idx)
                self._update_slots(old_pressed, idx)
                event.accept()
                return
            if not self.rect().contains(pos.toPoint()):
                self.close()
                event.accept()
                return
        elif event.button() == Qt.MouseButton.RightButton:
            self.close()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pressed = self._pressed_index
            self._pressed_index = None
            idx = self._index_at(event.position())
            self._set_hovered_index(idx)
            if pressed is not None:
                self._update_slots(pressed)
                if idx == pressed and 0 <= idx < len(self._pieces):
                    self._pick(self._pieces[idx])
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        clip = event.rect()
        w, h, m = self.width(), self.height(), self._margin

        touches_outer_margin = (
            clip.left() < m
            or clip.top() < m
            or clip.right() >= w - m
            or clip.bottom() >= h - m
        )
        touches_rounded_corner = (
            touches_outer_margin
            or clip.top() < self._radius
            or clip.bottom() >= h - self._radius
        )
        if touches_outer_margin:
            painter.fillRect(clip, self._bg_color)

        for i in range(len(self._pieces)):
            sr = self._slot_rect(i)
            if not sr.intersects(clip):
                continue
            slot_pm = self._hover_slots[i] if self._hovered_index == i else self._normal_slots[i]
            painter.drawPixmap(sr.topLeft(), slot_pm)
            if self._pressed_index == i and self._hovered_index == i:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self._pressed_color)
                painter.drawRoundedRect(QRectF(sr), self._slot_radius, self._slot_radius)

        if touches_rounded_corner:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(self._border_color, 2.0))
            painter.drawRoundedRect(QRectF(1.0, 1.0, float(w) - 2.0, float(h) - 2.0), self._radius, self._radius)

        painter.end()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)


class ChessBoardWidget(QWidget):
    move_executed = pyqtSignal(chess.Move)
    piece_slide_finished = pyqtSignal()
    skip_all_animations_requested = pyqtSignal()
    drawings_changed = pyqtSignal()
    board_clicked = pyqtSignal()
    corner_resize_started = pyqtSignal()
    corner_resize_delta = pyqtSignal(int)
    corner_resize_reset = pyqtSignal()
    def __init__(self, main_window=None, parent=None):
        super().__init__(parent)
        self.main_window = main_window
        self.board = chess.Board()
        self.flipped = False
        self.padding = scale(26) # Space for notation labels
        self.pieces = {}

        self.piece_set = DEFAULT_PIECE_SET
        self.piece_scale = 100
        self.theme_name = "Braun (Klassisch)"
        self.custom_board_light = None
        self.custom_board_dark = None
        self.custom_board_themes = {}
        self.custom_highlight_color = None
        self.custom_highlight_opacity = None
        self.piece_pixmaps = {}
        self._last_scaled_size = 0
        self.load_pieces()
        self.light_color, self.dark_color = THEMES["Braun (Klassisch)"]
        self.highlight_color = HIGHLIGHT_COLORS["Gelb (Standard)"]
        self._light_brush = QBrush(self.light_color)
        self._dark_brush = QBrush(self.dark_color)
        self._highlight_brush = QBrush(self.highlight_color)
        self.setMinimumSize(scale(320), scale(320))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self.corner_resize_enabled = False
        self._is_corner_resizing = False
        self._corner_resize_hovered = False
        self._corner_drag_start_global = None
        self._corner_drag_last_delta = None

        self.dragging_piece = None
        self.drag_start_square = None
        self.selected_square = None
        self.show_legal_moves = True
        self.click_to_start_enabled = False
        self._press_was_already_selected = False
        self._promotion_popup = None
        self._pending_promotion_click = None
        self.mouse_pos = QPointF()
        self.is_animating = False
        self.last_move = None
        self.hint_arrow = None
        self.solution_arrow = None
        self.solution_arrow_color = QColor("#81CDFF")
        self.solution_arrow_opacity = 90
        self.solution_arrow_outline = True
        self.solution_arrow_outline_width = 100
        self.solution_arrow_thickness = 50
        self.solution_arrow_style = "lichess"
        self.creator_move_arrow_color = QColor("#143C96")
        self.creator_move_arrow_opacity = 87
        self.creator_move_arrow_thickness = 50
        self.creator_move_arrow_style = "lichess"
        self.creator_move_arrow_outline = True
        self.creator_move_arrow_outline_width = 40
        self.creator_move_arrow_prio_mode = "opacity"
        self.creator_move_arrow_prio_opacity_strength = 80
        self.creator_move_arrow_prio_thickness_strength = 55
        self.explorer_arrows = [] 
        self.animating_piece_data = None

        # ChessBase-style user drawings (interactive arrows & square highlights)
        self.user_arrows = {}       # (from_sq, to_sq) -> QColor
        self.user_highlights = {}   # sq -> QColor
        self.drawing_palette = "modern"
        self.drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
        self.drawing_highlight_style = "frame"   # 'circle' | 'fill' | 'frame'
        self.drawing_frame_fill_enabled = False
        self.drawing_frame_fill_opacity = 15     # 0-100 (% of base color inside rounded frame)
        self.drawing_arrow_opacity = 100         # 0-100
        self.drawing_highlight_opacity = 100     # 0-100
        self.drawing_arrow_thickness = 7         # 0-100 non-linear slider (7 -> 70%)
        self.drawing_arrow_style = "lichess"     # 'lichess' | 'chessbase' | 'chevron' | 'hollow'
        self.drawing_keybindings = get_drawing_keybindings()
        self.clear_drawings_on_left_click = True
        self.is_drawing = False
        self.drawing_start_sq = None
        self.drawing_current_sq = None
        self.drawing_color = None
        self.drawing_highlight_color = None  
        
        # New QVariantAnimation for premium, smooth piece slides
        self.move_anim = QVariantAnimation(self)
        self.move_anim.valueChanged.connect(self._on_animation_frame)
        self.move_anim.finished.connect(self._on_animation_finished)
        self.move_anim.setEasingCurve(QEasingCurve.Type.OutSine)
        
        # High-Precision Animation Driver matching monitor refresh rate
        self.precise_anim_timer = QTimer(self)
        self.precise_anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.precise_anim_timer.timeout.connect(self._on_precise_anim_tick)

        # Animation Debug & Smoothness Options
        self.debug_anim = False  # Set False to disable debug overlay and FPS console logs
        self.enable_piece_lift = False  # Set False for Lichess-style flat 2D slide (no 1.15 scale jitter)
        self._anim_start_time = 0.0
        self._anim_frame_times = []
        self._anim_setup_ms = 0.0
        self._inter_move_ms = 0.0
        self._last_slide_end_time = 0.0
        self._last_anim_stats = None
        self._last_configured_anim_speed = None
        self._duration_lut = {}
        self._gc_disabled_for_anim = False
        self._winmm_timer_active = False
        self._gc_disabled_for_drag = False
        self._winmm_timer_active_for_drag = False
        self._drag_frame_pending = False
        self._drag_dirty = False
        self._drag_last_flush_t = 0.0
        self._last_painted_drag_rect = None
        self._drag_repaint_timer = QTimer(self)
        self._drag_repaint_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._drag_repaint_timer.timeout.connect(self._flush_drag_update)
        self._snapshot_skip_sq = None
        self._coord_color = QColor("#4b4b4b")
        self._coord_font_cache = None
        self._board_snapshot = None
        self._snapshot_buffer = None
        self._snapshot_meta = None
        self._snapshot_flipped = None
        self._snapshot_size = None
        self._squares_pixmap = None
        self._squares_pixmap_key = None
        self._last_anim_dirty_rect = None
        self._pending_prev_anim_dirty_rect = None
        self._last_drag_dirty_rect = None
        self._anim_frame_pending = False
        self._needs_full_board_paint = True
        self._is_resizing = False
        self._resize_settle_timer = QTimer(self)
        self._resize_settle_timer.setSingleShot(True)
        self._resize_settle_timer.setInterval(90)
        self._resize_settle_timer.timeout.connect(self._on_resize_settled)
        self.update_animation_metrics()

    def _invalidate_snapshot(self, preserve_buffer=False):
        """Invalidates the cached static board snapshot."""
        self._board_snapshot = None
        self._snapshot_skip_sq = None
        if not preserve_buffer:
            self._snapshot_meta = None
        if not self.is_animating:
            self._last_anim_dirty_rect = None

    def _on_resize_settled(self):
        """Re-rasterizes crisp SVG piece pixmaps once interactive resizing pauses."""
        self._is_resizing = False
        _, square_size, _, _ = self.get_metrics()
        self._update_pixmap_cache(square_size)
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update()

    def resizeEvent(self, event):
        self._invalidate_snapshot()
        self._squares_pixmap = None
        self._squares_pixmap_key = None
        self._needs_full_board_paint = True
        if self.piece_pixmaps:
            self._is_resizing = True
            self._resize_settle_timer.start()
        super().resizeEvent(event)

    def update_animation_metrics(self, anim_speed=None, target_fps=None):
        """
        Pre-calculates frame-quantized animation durations and high-precision timer interval.
        Couples animation duration to integer monitor VSync refresh cycles with square-root distance scaling.
        """
        if anim_speed is None:
            tm = getattr(self.main_window, 'training_manager', None) if self.main_window else None
            if tm and hasattr(tm, 'get_setting'):
                anim_speed = tm.get_setting("anim_speed") or 200
            else:
                anim_speed = 200
                
        if target_fps is not None:
            self.target_fps = target_fps
        else:
            self.target_fps = self.get_screen_refresh_rate()
        frame_interval_ms = 1000.0 / float(self.target_fps)
        self.timer_interval = max(1, int(frame_interval_ms))
        self._last_configured_anim_speed = anim_speed

        # Precompute quantized durations for all possible (dx, dy) distances (0..7) on an 8x8 chess board
        self._duration_lut = {}
        for dx in range(8):
            for dy in range(8):
                dist = math.hypot(dx, dy)
                if dist <= 0:
                    dist = 1.0
                # Square-root distance scaling centered on 2-square pawn push (d = 2.0)
                # scale = 0.70 + 0.30 * sqrt(d / 2.0)
                scale_factor = 0.70 + 0.30 * math.sqrt(dist / 2.0)
                raw_dur = float(anim_speed) * scale_factor
                target_frames = max(1, int(round(raw_dur / frame_interval_ms)))
                self._duration_lut[(dx, dy)] = float(target_frames * frame_interval_ms)

        target_frames_base = max(1, int(round(float(anim_speed) / frame_interval_ms)))
        self.anim_duration = float(target_frames_base * frame_interval_ms)

    def get_metrics(self):
        """
        Calculates board dimensions and symmetrically centered coordinates.
        Guarantees equal padding and zero horizontal/vertical bias on all aspect ratios.
        """
        w = self.width()
        h = self.height()
        side = max(0, min(w, h) - self.padding * 2)
        square_size = side / 8.0
        x_offset = float((w - side) / 2.0)
        y_offset = float((h - side) / 2.0)
        return side, square_size, x_offset, y_offset

    def set_theme(self, theme_name, custom_light=None, custom_dark=None, custom_themes=None):
        if isinstance(theme_name, str):
            theme_name = normalize_text_encoding(theme_name)
        self.theme_name = theme_name
        if custom_light is not None:
            self.custom_board_light = custom_light
        if custom_dark is not None:
            self.custom_board_dark = custom_dark
        if isinstance(custom_themes, dict):
            self.custom_board_themes = dict(custom_themes)
        self.light_color, self.dark_color = resolve_board_theme_colors(
            theme_name,
            custom_light=self.custom_board_light,
            custom_dark=self.custom_board_dark,
            custom_themes=self.custom_board_themes,
        )
        self._light_brush = QBrush(self.light_color)
        self._dark_brush = QBrush(self.dark_color)
        self._squares_pixmap = None
        self._squares_pixmap_key = None
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update()

    def set_highlight_color(self, color_name_or_color, custom_hex=None, custom_opacity_pct=None):
        if custom_hex is not None:
            self.custom_highlight_color = custom_hex
        if custom_opacity_pct is not None:
            self.custom_highlight_opacity = custom_opacity_pct
        self.highlight_color = resolve_highlight_qcolor(
            color_name_or_color,
            custom_hex=self.custom_highlight_color,
            custom_opacity_pct=self.custom_highlight_opacity,
        )
        self._highlight_brush = QBrush(self.highlight_color)
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update()

    def set_show_legal_moves(self, enabled: bool):
        enabled = bool(enabled)
        if self.show_legal_moves != enabled:
            self.show_legal_moves = enabled
            self._invalidate_snapshot()
            self._needs_full_board_paint = True
            self.update()

    def set_click_to_start_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if self.click_to_start_enabled != enabled:
            self.click_to_start_enabled = enabled
            self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def clear_selection(self):
        self._pending_promotion_click = None
        if self.selected_square is not None:
            self.selected_square = None
            self._invalidate_snapshot()
            self.update()

    def load_pieces(self, piece_set=None, piece_scale=None):
        if piece_set is not None:
            self.piece_set = piece_set or DEFAULT_PIECE_SET
        if piece_scale is not None:
            self.piece_scale = clamp_piece_scale(piece_scale)
        self.pieces = load_piece_set_assets(self.piece_set)
        self.piece_pixmaps = {}
        self._last_scaled_size = 0

    def set_piece_set(self, piece_set: str, piece_scale=None):
        target_set = piece_set or DEFAULT_PIECE_SET
        target_scale = self.piece_scale if piece_scale is None else clamp_piece_scale(piece_scale)
        if target_set == self.piece_set and target_scale == self.piece_scale and self.pieces:
            return
        self.load_pieces(piece_set=target_set, piece_scale=target_scale)
        _, square_size, _, _ = self.get_metrics()
        if square_size > 0:
            self._update_pixmap_cache(square_size)
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update()

    def set_piece_scale(self, piece_scale: int):
        target_scale = clamp_piece_scale(piece_scale)
        if target_scale == self.piece_scale:
            return
        self.piece_scale = target_scale
        self.piece_pixmaps = {}
        self._last_scaled_size = 0
        _, square_size, _, _ = self.get_metrics()
        if square_size > 0:
            self._update_pixmap_cache(square_size)
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update()

    def _update_pixmap_cache(self, square_size):
        if getattr(self, '_is_resizing', False) and self.piece_pixmaps:
            return
        dpr = self.devicePixelRatioF()
        scaled_size = int(square_size * dpr)
        if scaled_size <= 0 or scaled_size == self._last_scaled_size:
            return
        self._last_scaled_size = scaled_size
        self.piece_pixmaps = bake_piece_pixmaps(
            self.piece_set,
            square_size,
            dpr,
            piece_scale=self.piece_scale,
        )

    def set_fen(self, fen):
        self.board.set_fen(fen)
        self._pending_promotion_click = None
        self.last_move = None
        self.hint_arrow = None
        self.solution_arrow = None
        self.explorer_arrows = []
        self.clear_user_drawings()
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update() 

    def get_square_from_pos(self, pos):
        side, square_size, x_offset, y_offset = self.get_metrics()
        x = pos.x() - x_offset
        y = pos.y() - y_offset
        if x < 0 or x >= side or y < 0 or y >= side: return None
        col = int(x / square_size)
        row = int(y / square_size)
        rank = row if self.flipped else 7 - row
        file = 7 - col if self.flipped else col
        return chess.square(file, rank)

    def set_drawing_keybindings(self, custom_bindings=None):
        """Updates active modifier bindings for right-click drawing colors."""
        self.drawing_keybindings = get_drawing_keybindings(custom_bindings)

    def _get_draw_color_name(self, modifiers):
        """Maps keyboard modifiers to arrow/highlight color using configured drawing_keybindings."""
        pressed = []
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            pressed.append("Ctrl")
        if modifiers & Qt.KeyboardModifier.AltModifier:
            pressed.append("Alt")
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            pressed.append("Shift")
        return resolve_drawing_color_for_modifiers(
            pressed, getattr(self, "drawing_keybindings", None)
        )

    def clear_user_drawings(self, emit_signal=True):
        """Clears all user-drawn arrows and square highlights."""
        had_drawings = bool(self.user_arrows or self.user_highlights)
        self.user_arrows.clear()
        self.user_highlights.clear()
        self.is_drawing = False
        self.drawing_start_sq = None
        self.drawing_current_sq = None
        self.drawing_color = None
        self.drawing_highlight_color = None
        self._invalidate_snapshot(preserve_buffer=not had_drawings)
        if had_drawings:
            self._needs_full_board_paint = True
        if had_drawings and emit_signal:
            self.drawings_changed.emit()

    def clear_user_arrows(self):
        """Clears all user-drawn arrows."""
        if self.user_arrows:
            self.user_arrows.clear()
            self._invalidate_snapshot()
            self.update()
            self.drawings_changed.emit()

    def clear_user_highlights(self):
        """Clears all user-drawn square highlights."""
        if self.user_highlights:
            self.user_highlights.clear()
            self._invalidate_snapshot()
            self.update()
            self.drawings_changed.emit()

    def add_user_arrow(self, start_sq, end_sq, color="green"):
        """Programmatically adds or updates an arrow between two squares."""
        col = USER_ARROW_COLORS.get(color, color) if isinstance(color, str) else color
        self.user_arrows[(start_sq, end_sq)] = col
        self._invalidate_snapshot()
        self.update()
        self.drawings_changed.emit()

    def remove_user_arrow(self, start_sq, end_sq):
        """Removes a user-drawn arrow."""
        if (start_sq, end_sq) in self.user_arrows:
            del self.user_arrows[(start_sq, end_sq)]
            self._invalidate_snapshot()
            self.update()
            self.drawings_changed.emit()

    def add_user_highlight(self, sq, color="green"):
        """Programmatically adds or updates a square highlight."""
        col = USER_HIGHLIGHT_COLORS.get(color, color) if isinstance(color, str) else color
        self.user_highlights[sq] = col
        self._invalidate_snapshot()
        self.update()
        self.drawings_changed.emit()

    def remove_user_highlight(self, sq):
        """Removes a user-drawn square highlight."""
        if sq in self.user_highlights:
            del self.user_highlights[sq]
            self._invalidate_snapshot()
            self.update()
            self.drawings_changed.emit()

    def load_user_drawings_from_comment(self, comment_text: str) -> bool:
        """
        Retroactively extracts [%csl ...] and [%cal ...] tags from a comment string
        (or multilingual JSON string) and displays the arrows and highlights on the board.
        Returns True if any arrows or highlights were loaded.
        """
        from opening_fenix.core.utils import parse_chessbase_annotations, parse_comment
        resolved = parse_comment(comment_text) if comment_text else ""
        parsed = parse_chessbase_annotations(resolved) if resolved else {"arrows": [], "highlights": []}
        if not parsed["arrows"] and not parsed["highlights"] and comment_text:
            parsed = parse_chessbase_annotations(comment_text)
        self.user_arrows.clear()
        self.user_highlights.clear()
        for sq, col_name in parsed["highlights"]:
            self.user_highlights[sq] = USER_HIGHLIGHT_COLORS.get(col_name, USER_HIGHLIGHT_COLORS["green"])
        for from_sq, to_sq, col_name in parsed["arrows"]:
            self.user_arrows[(from_sq, to_sq)] = USER_ARROW_COLORS.get(col_name, USER_ARROW_COLORS["green"])
        self._invalidate_snapshot()
        self._needs_full_board_paint = True
        self.update()
        return bool(self.user_arrows or self.user_highlights)

    def get_chessbase_annotation_tags(self) -> str:
        """Serializes the current board arrows and highlights into standard [%csl ...] and [%cal ...] tags."""
        from opening_fenix.core.utils import serialize_chessbase_annotations
        return serialize_chessbase_annotations(self.user_arrows, self.user_highlights)

    def _get_corner_grip_rect(self) -> QRectF:
        """Returns the hit-test rect for the bottom-right corner resize grip in widget coordinates."""
        if not getattr(self, 'corner_resize_enabled', False):
            return QRectF()
        side, _, x_offset, y_offset = self.get_metrics()
        if side <= 0 or self.padding <= 0:
            return QRectF()
        rx = x_offset + side
        by = y_offset + side
        grip_w = max(scale(14), min(float(self.padding) + scale(2), scale(26)))
        return QRectF(rx - scale(2), by - scale(2), grip_w, grip_w)

    def _is_in_corner_grip(self, pos: QPointF) -> bool:
        rect = self._get_corner_grip_rect()
        return (not rect.isEmpty()) and rect.contains(pos)

    def _paint_corner_resize_grip(self, painter: QPainter):
        """Draws a subtle 3-stripe diagonal resize indicator at the bottom-right corner of the board."""
        if not getattr(self, 'corner_resize_enabled', False):
            return
        side, _, x_offset, y_offset = self.get_metrics()
        if side <= 0 or self.padding <= 0:
            return
        from opening_fenix.gui.widgets.common import paint_corner_resize_grip
        rx = x_offset + side
        by = y_offset + side
        active = bool(getattr(self, '_is_corner_resizing', False) or getattr(self, '_corner_resize_hovered', False))
        pad = max(scale(10), min(float(self.padding) - scale(3), scale(18)))
        paint_corner_resize_grip(painter, rx, by, pad, active=active)

    def mousePressEvent(self, event):
        if not self.hasFocus():
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and getattr(self, 'corner_resize_enabled', False)
            and self._is_in_corner_grip(event.position())
        ):
            self._press_was_already_selected = False
            self._is_corner_resizing = True
            self._corner_resize_hovered = True
            gpos = event.globalPosition() if hasattr(event, 'globalPosition') else QPointF(self.mapToGlobal(event.position().toPoint()))
            self._corner_drag_start_global = QPointF(gpos)
            self._corner_drag_last_delta = 0
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            self.corner_resize_started.emit()
            self.update(self._get_corner_grip_rect().adjusted(-4, -4, 4, 4).toAlignedRect())
            event.accept()
            return

        was_animating = bool(self.is_animating)
        if self.is_animating:
            self.skip_all_animations_requested.emit()
            if self.is_animating: # Fallback if no skip handler is connected
                if self.animating_piece_data:
                    self.move_anim.stop()
                    self.precise_anim_timer.stop()
                    move = self.animating_piece_data['move']
                    self.board.push(move)
                    self.last_move = move
                    self.animating_piece_data = None
                    self._invalidate_snapshot()
                    self.is_animating = False
                    if getattr(self, '_gc_disabled_for_anim', False):
                        gc.enable()
                        self._gc_disabled_for_anim = False
                    self.piece_slide_finished.emit()
                    self.update()
            # Allow the click to proceed to pick up a piece

        # Right-click: Start drawing arrow / highlight (ChessBase style)
        if event.button() == Qt.MouseButton.RightButton:
            square = self.get_square_from_pos(event.position())
            if square is not None:
                self.is_drawing = True
                self.drawing_start_sq = square
                self.drawing_current_sq = square
                mods = event.modifiers() if hasattr(event, 'modifiers') else Qt.KeyboardModifier.NoModifier
                color_name = self._get_draw_color_name(mods)
                self.drawing_color = USER_ARROW_COLORS[color_name]
                self.drawing_highlight_color = USER_HIGHLIGHT_COLORS[color_name]
                self.update()
            return

        # Left-click: Make move (click-to-move or drag-and-drop) or clear existing drawings
        if event.button() == Qt.MouseButton.LeftButton:
            if self._promotion_popup is not None:
                try:
                    self._promotion_popup.close()
                except Exception:
                    pass
                self._promotion_popup = None
                return

            if not was_animating and self.click_to_start_enabled and not self.is_animating:
                self.clear_selection()
                self.board_clicked.emit()
                return

            square = self.get_square_from_pos(event.position())
            # In Trainer (ChessBase/Lichess): Left-clicking an empty square or outside clears temporary drawings.
            # Disabled in Creator (clear_drawings_on_left_click=False) so saved annotations aren't accidentally wiped.
            if self.clear_drawings_on_left_click and (self.user_arrows or self.user_highlights):
                if square is None or self.board.piece_at(square) is None:
                    self.clear_user_drawings()
                    self.update()

            # Validate existing selection against current board state
            active_sel = self._get_active_selection_square(include_drag=False)

            # Click-to-move: if a friendly piece is already selected, try moving it to the clicked square
            if active_sel is not None and square is not None and square != active_sel:
                if self._attempt_user_move(active_sel, square, defer_promotion=True):
                    return

            if square is not None:
                piece = self.board.piece_at(square)
                if piece and piece.color == self.board.turn:
                    self._press_was_already_selected = (active_sel == square)
                    self.selected_square = square
                    self.dragging_piece = piece
                    self.drag_start_square = square
                    self.mouse_pos = event.position()
                    self._begin_drag_perf_mode()
                    self._invalidate_snapshot(preserve_buffer=True)
                    self._last_drag_dirty_rect = self._get_drag_dirty_rect()
                    self._last_painted_drag_rect = None
                    self._drag_dirty = False
                    self._drag_frame_pending = False
                    self._drag_last_flush_t = time.perf_counter()
                    self._drag_repaint_timer.start(self.timer_interval)
                    self.update()
                    return

            # Clicked empty non-target square, opponent non-capture piece, or outside board -> deselect
            self._press_was_already_selected = False
            if self.selected_square is not None:
                self.selected_square = None
                self._invalidate_snapshot()
                self.update()

    def mouseDoubleClickEvent(self, event):
        """Double-left-clicking corner grip resets size; double-left-clicking an empty square clears all drawings."""
        if (
            event.button() == Qt.MouseButton.LeftButton
            and getattr(self, 'corner_resize_enabled', False)
            and self._is_in_corner_grip(event.position())
        ):
            self._is_corner_resizing = False
            self._corner_drag_start_global = None
            self._corner_drag_last_delta = None
            self.corner_resize_reset.emit()
            event.accept()
            return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self.click_to_start_enabled
            and not self.is_animating
            and self._promotion_popup is None
        ):
            square = self.get_square_from_pos(event.position())
            if square is not None and self.board.piece_at(square) is None:
                if self.user_arrows or self.user_highlights:
                    self.clear_user_drawings()
                    self.update()
                return
        if isinstance(event, QMouseEvent):
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if getattr(self, '_is_corner_resizing', False) and self._corner_drag_start_global is not None:
            gpos = event.globalPosition() if hasattr(event, 'globalPosition') else QPointF(self.mapToGlobal(event.position().toPoint()))
            dx = gpos.x() - self._corner_drag_start_global.x()
            dy = gpos.y() - self._corner_drag_start_global.y()
            delta = int(round((dx + dy) / 2.0))
            if delta != self._corner_drag_last_delta:
                self._corner_drag_last_delta = delta
                self.corner_resize_delta.emit(delta)
            event.accept()
            return

        if self.is_drawing:
            square = self.get_square_from_pos(event.position())
            if square != self.drawing_current_sq:
                self.drawing_current_sq = square
                self.update()
            return

        if self.dragging_piece:
            self.mouse_pos = event.position()
            self._drag_dirty = True
            if (
                not self._drag_frame_pending
                and (time.perf_counter() - self._drag_last_flush_t) >= (self.timer_interval / 1000.0)
            ):
                self._flush_drag_update()
            return

        if getattr(self, 'corner_resize_enabled', False):
            in_grip = self._is_in_corner_grip(event.position())
            if in_grip != getattr(self, '_corner_resize_hovered', False):
                self._corner_resize_hovered = in_grip
                if in_grip:
                    self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                else:
                    self.unsetCursor()
                self.update(self._get_corner_grip_rect().adjusted(-4, -4, 4, 4).toAlignedRect())

    def leaveEvent(self, event):
        if getattr(self, '_corner_resize_hovered', False) and not getattr(self, '_is_corner_resizing', False):
            self._corner_resize_hovered = False
            self.unsetCursor()
            self.update(self._get_corner_grip_rect().adjusted(-4, -4, 4, 4).toAlignedRect())
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and getattr(self, '_is_corner_resizing', False):
            self._is_corner_resizing = False
            self._corner_drag_start_global = None
            self._corner_drag_last_delta = None
            in_grip = bool(getattr(self, 'corner_resize_enabled', False) and self._is_in_corner_grip(event.position()))
            self._corner_resize_hovered = in_grip
            if in_grip:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            else:
                self.unsetCursor()
            self.update()
            event.accept()
            return

        # Right-click release: Finalize arrow or square highlight
        if event.button() == Qt.MouseButton.RightButton and self.is_drawing:
            end_square = self.get_square_from_pos(event.position())
            start_square = self.drawing_start_sq
            changed = False
            if start_square is not None and end_square is not None:
                changed = True
                if start_square == end_square:
                    # Toggle or update square highlight
                    h_col = self.drawing_highlight_color
                    if start_square in self.user_highlights and self.user_highlights[start_square] == h_col:
                        del self.user_highlights[start_square]
                    else:
                        self.user_highlights[start_square] = h_col
                else:
                    # Toggle or update arrow
                    a_col = self.drawing_color
                    arrow_key = (start_square, end_square)
                    if arrow_key in self.user_arrows and self.user_arrows[arrow_key] == a_col:
                        del self.user_arrows[arrow_key]
                    else:
                        self.user_arrows[arrow_key] = a_col
            self.is_drawing = False
            self.drawing_start_sq = None
            self.drawing_current_sq = None
            self.drawing_color = None
            self.drawing_highlight_color = None
            if changed:
                self._invalidate_snapshot()
            self.update()
            if changed:
                self.drawings_changed.emit()
            return

        if event.button() == Qt.MouseButton.LeftButton and self._pending_promotion_click is not None:
            from_sq, to_sq, color = self._pending_promotion_click
            self._pending_promotion_click = None
            self._show_promotion_picker(from_sq, to_sq, color)
            return

        if self.dragging_piece:
            end_square = self.get_square_from_pos(event.position())
            drag_start = self.drag_start_square
            was_already_selected = self._press_was_already_selected
            self._press_was_already_selected = False

            # Clear dragging state immediately so any repaint inside the signal handler knows the drag is done
            self.dragging_piece = None
            self.drag_start_square = None
            self._last_drag_dirty_rect = None
            self._end_drag_perf_mode()

            if end_square is not None and drag_start is not None:
                if end_square == drag_start:
                    # Click-and-release on the same square: toggle click-to-move selection
                    self.selected_square = None if was_already_selected else drag_start
                else:
                    self._attempt_user_move(drag_start, end_square)
                    self.selected_square = None
            else:
                self.selected_square = None

            if not self.is_animating:
                self._invalidate_snapshot(preserve_buffer=True)
            self.update()

    def _get_active_selection_square(self, include_drag: bool = True):
        """Returns the currently selected/dragged square if it still holds a friendly piece."""
        sq = self.drag_start_square if (include_drag and self.dragging_piece is not None) else self.selected_square
        if sq is None:
            return None
        piece = self.board.piece_at(sq)
        if piece is None or piece.color != self.board.turn:
            self.selected_square = None
            return None
        return sq

    def _resolve_castling_move(self, from_sq, to_sq, moving_piece):
        """Supports ChessBase/Lichess-style castling by dragging/clicking the King onto its own Rook."""
        if moving_piece is None or moving_piece.piece_type != chess.KING:
            return None
        target = self.board.piece_at(to_sq)
        if target and target.color == moving_piece.color and target.piece_type == chess.ROOK:
            for cand in self.board.legal_moves:
                if self.board.is_castling(cand):
                    if chess.square_file(to_sq) > chess.square_file(from_sq) and self.board.is_kingside_castling(cand):
                        return cand
                    if chess.square_file(to_sq) < chess.square_file(from_sq) and self.board.is_queenside_castling(cand):
                        return cand
        return None

    def _attempt_user_move(self, from_sq, to_sq, defer_promotion: bool = False) -> bool:
        """
        Attempts to execute a move from `from_sq` to `to_sq`.
        Opens the promotion picker for pawn promotions (deferred until mouse release for
        click-to-move so Qt::Popup never opens mid-press and splits Win32 mouse capture);
        otherwise emits `move_executed` if legal.
        Returns True if the move was legal (or opened/queued the promotion picker), False otherwise.
        """
        moving_piece = self.board.piece_at(from_sq)
        if moving_piece is None or moving_piece.color != self.board.turn:
            return False

        # 1. King-onto-Rook castling shortcut
        castle_move = self._resolve_castling_move(from_sq, to_sq, moving_piece)
        if castle_move is not None and castle_move in self.board.legal_moves:
            self.selected_square = None
            self.clear_user_drawings(emit_signal=self.clear_drawings_on_left_click)
            self._invalidate_snapshot()
            self.move_executed.emit(castle_move)
            self.update()
            return True

        # 2. Pawn promotion (offer Queen / Knight / Rook / Bishop picker)
        if moving_piece.piece_type == chess.PAWN and chess.square_rank(to_sq) in (0, 7):
            promo_moves = [
                m for m in self.board.legal_moves
                if m.from_square == from_sq and m.to_square == to_sq and m.promotion is not None
            ]
            if promo_moves:
                self.selected_square = None
                self._invalidate_snapshot()
                self.update()
                if defer_promotion:
                    self._pending_promotion_click = (from_sq, to_sq, moving_piece.color)
                else:
                    self._show_promotion_picker(from_sq, to_sq, moving_piece.color)
                return True

        # 3. Standard legal move
        move = chess.Move(from_sq, to_sq)
        if move in self.board.legal_moves:
            self.selected_square = None
            self.clear_user_drawings(emit_signal=self.clear_drawings_on_left_click)
            self._invalidate_snapshot()
            self.move_executed.emit(move)
            self.update()
            return True

        return False

    def _show_promotion_picker(self, from_sq, to_sq, color: bool):
        """Displays a floating promotion piece picker anchored over the target square."""
        if self._promotion_popup is not None:
            try:
                self._promotion_popup.close()
            except Exception:
                pass
            self._promotion_popup = None

        _, square_size, x_offset, y_offset = self.get_metrics()
        self._update_pixmap_cache(square_size)

        f = chess.square_file(to_sq)
        r = chess.square_rank(to_sq)
        col = 7 - f if self.flipped else f
        row = r if self.flipped else 7 - r
        expand_upward = (row >= 4)

        popup = PromotionPickerPopup(self, color, square_size, expand_upward=expand_upward)
        self._promotion_popup = popup

        def _on_picked(piece_type: int):
            self._promotion_popup = None
            move = chess.Move(from_sq, to_sq, promotion=piece_type)
            if move in self.board.legal_moves:
                self.clear_user_drawings(emit_signal=self.clear_drawings_on_left_click)
                self._invalidate_snapshot()
                self.move_executed.emit(move)
                self.update()

        def _on_destroyed(*_args):
            if self._promotion_popup is popup:
                self._promotion_popup = None

        popup.promotion_selected.connect(_on_picked)
        popup.destroyed.connect(_on_destroyed)

        sq_x = x_offset + col * square_size
        sq_y = y_offset + row * square_size
        margin = popup._margin
        if expand_upward:
            local_pt = QPoint(int(round(sq_x)) - margin, int(round(sq_y + square_size)) - popup.height() + margin)
        else:
            local_pt = QPoint(int(round(sq_x)) - margin, int(round(sq_y)) - margin)

        global_pt = self.mapToGlobal(local_pt)
        popup.move(global_pt)
        popup.show()

    def _draw_arrow(
        self,
        painter,
        start,
        end,
        color,
        square_size,
        thickness_scale: float = 1.0,
        style: str = "lichess",
        white_outline: bool = False,
        white_outline_width: int = 100,
    ):
        f1, r1 = chess.square_file(start), chess.square_rank(start)
        f2, r2 = chess.square_file(end), chess.square_rank(end)
        if self.flipped:
            r1, c1 = r1, 7 - f1
            r2, c2 = r2, 7 - f2
        else:
            r1, c1 = 7 - r1, f1
            r2, c2 = 7 - r2, f2

        x1, y1 = (c1 + 0.5) * square_size, (r1 + 0.5) * square_size
        x2, y2 = (c2 + 0.5) * square_size, (r2 + 0.5) * square_size
        paint_styled_arrow(
            painter, x1, y1, x2, y2, color, square_size,
            thickness_scale=thickness_scale, style=style,
            white_outline=white_outline, white_outline_width=white_outline_width,
        )

    def _get_solution_move_info(self):
        """Returns (from_sq, to_sq, promotion) for the active solution_arrow, or None."""
        sol = self.solution_arrow
        if not sol:
            return None
        if isinstance(sol, chess.Move):
            return sol.from_square, sol.to_square, sol.promotion
        if isinstance(sol, (tuple, list)) and len(sol) >= 2:
            return sol[0], sol[1], None
        return None

    def set_drawing_style(
        self,
        palette=None,
        highlight_style=None,
        arrow_opacity=None,
        highlight_opacity=None,
        arrow_thickness=None,
        custom_colors=None,
        frame_fill_enabled=None,
        frame_fill_opacity=None,
        arrow_style=None,
    ):
        """Updates how Creator / comment arrows and square highlights are rendered."""
        changed = False
        if palette is not None:
            p = str(palette) if (str(palette) in DRAWING_PALETTES or str(palette) == "custom") else "modern"
            if p != self.drawing_palette:
                self.drawing_palette = p
                changed = True
        if custom_colors is not None and isinstance(custom_colors, dict):
            merged = dict(DRAWING_PALETTES["modern"])
            for k, v in custom_colors.items():
                if k in merged and QColor(str(v)).isValid():
                    merged[k] = QColor(str(v)).name().upper()
            if merged != getattr(self, 'drawing_custom_colors', None):
                self.drawing_custom_colors = merged
                changed = True
        if highlight_style is not None:
            hs = str(highlight_style) if str(highlight_style) in ("circle", "fill", "frame") else "frame"
            if hs != self.drawing_highlight_style:
                self.drawing_highlight_style = hs
                changed = True
        if frame_fill_enabled is not None:
            ffe = bool(frame_fill_enabled)
            if ffe != getattr(self, 'drawing_frame_fill_enabled', False):
                self.drawing_frame_fill_enabled = ffe
                changed = True
        if frame_fill_opacity is not None:
            try:
                ffo = max(0, min(100, int(frame_fill_opacity)))
            except (TypeError, ValueError):
                ffo = 15
            if ffo != getattr(self, 'drawing_frame_fill_opacity', 15):
                self.drawing_frame_fill_opacity = ffo
                changed = True
        if arrow_opacity is not None:
            try:
                ao = max(0, min(100, int(arrow_opacity)))
            except (TypeError, ValueError):
                ao = 100
            if ao != self.drawing_arrow_opacity:
                self.drawing_arrow_opacity = ao
                changed = True
        if highlight_opacity is not None:
            try:
                ho = max(0, min(100, int(highlight_opacity)))
            except (TypeError, ValueError):
                ho = 100
            if ho != self.drawing_highlight_opacity:
                self.drawing_highlight_opacity = ho
                changed = True
        if arrow_thickness is not None:
            at = normalize_drawing_thickness_slider(arrow_thickness)
            if at != self.drawing_arrow_thickness:
                self.drawing_arrow_thickness = at
                changed = True
        if arrow_style is not None:
            ast = str(arrow_style) if str(arrow_style) in ARROW_STYLE_CHOICES else "lichess"
            if ast != getattr(self, 'drawing_arrow_style', 'lichess'):
                self.drawing_arrow_style = ast
                changed = True
        if changed:
            self._invalidate_snapshot()
            self._needs_full_board_paint = True
            self.update()

    def set_solution_arrow_style(self, color=None, opacity=None, outline=None, outline_width=None, thickness=None, style=None):
        """Updates the customizable move-hint arrow style (color, opacity 0-100, white outline & width, thickness 0-100, shape style)."""
        changed = False
        if color is not None:
            parsed = color if isinstance(color, QColor) else QColor(str(color))
            if not parsed.isValid():
                parsed = QColor("#81CDFF")
            if parsed.rgb() != self.solution_arrow_color.rgb():
                self.solution_arrow_color = QColor(parsed.red(), parsed.green(), parsed.blue())
                changed = True
        if opacity is not None:
            try:
                clamped = max(0, min(100, int(opacity)))
            except (TypeError, ValueError):
                clamped = 90
            if clamped != self.solution_arrow_opacity:
                self.solution_arrow_opacity = clamped
                changed = True
        if outline is not None:
            outline_bool = bool(outline)
            if outline_bool != self.solution_arrow_outline:
                self.solution_arrow_outline = outline_bool
                changed = True
        if outline_width is not None:
            try:
                ow = max(20, min(250, int(outline_width)))
            except (TypeError, ValueError):
                ow = 100
            if ow != getattr(self, 'solution_arrow_outline_width', 100):
                self.solution_arrow_outline_width = ow
                changed = True
        if thickness is not None:
            thk = normalize_drawing_thickness_slider(thickness)
            if thk != getattr(self, 'solution_arrow_thickness', 50):
                self.solution_arrow_thickness = thk
                changed = True
        if style is not None:
            st = str(style) if str(style) in ARROW_STYLE_CHOICES else "lichess"
            if st != getattr(self, 'solution_arrow_style', 'lichess'):
                self.solution_arrow_style = st
                changed = True
        if changed:
            self._invalidate_snapshot()
            self._needs_full_board_paint = True
            self.update()

    def set_creator_move_arrow_style(
        self,
        color=None,
        opacity=None,
        thickness=None,
        style=None,
        outline=None,
        outline_width=None,
        prio_mode=None,
        prio_opacity_strength=None,
        prio_thickness_strength=None,
    ):
        """Updates how Creator 'Show Move Arrows' (explorer_arrows) are rendered."""
        changed = False
        if color is not None:
            parsed = color if isinstance(color, QColor) else QColor(str(color))
            if not parsed.isValid():
                parsed = QColor("#143C96")
            if parsed.rgb() != self.creator_move_arrow_color.rgb():
                self.creator_move_arrow_color = QColor(parsed.red(), parsed.green(), parsed.blue())
                changed = True
        if opacity is not None:
            try:
                clamped = max(10, min(100, int(opacity)))
            except (TypeError, ValueError):
                clamped = 87
            if clamped != self.creator_move_arrow_opacity:
                self.creator_move_arrow_opacity = clamped
                changed = True
        if thickness is not None:
            thk = normalize_drawing_thickness_slider(thickness)
            if thk != getattr(self, 'creator_move_arrow_thickness', 50):
                self.creator_move_arrow_thickness = thk
                changed = True
        if style is not None:
            st = str(style) if str(style) in ARROW_STYLE_CHOICES else "lichess"
            if st != getattr(self, 'creator_move_arrow_style', 'lichess'):
                self.creator_move_arrow_style = st
                changed = True
        if outline is not None:
            outline_bool = bool(outline)
            if outline_bool != getattr(self, 'creator_move_arrow_outline', True):
                self.creator_move_arrow_outline = outline_bool
                changed = True
        if outline_width is not None:
            try:
                ow = max(20, min(250, int(outline_width)))
            except (TypeError, ValueError):
                ow = 40
            if ow != getattr(self, 'creator_move_arrow_outline_width', 40):
                self.creator_move_arrow_outline_width = ow
                changed = True
        if prio_mode is not None:
            pm = str(prio_mode) if str(prio_mode) in CREATOR_MOVE_ARROW_PRIO_MODES else "opacity"
            if pm != getattr(self, 'creator_move_arrow_prio_mode', 'opacity'):
                self.creator_move_arrow_prio_mode = pm
                changed = True
        if prio_opacity_strength is not None:
            try:
                os_val = max(10, min(100, int(prio_opacity_strength)))
            except (TypeError, ValueError):
                os_val = 80
            if os_val != getattr(self, 'creator_move_arrow_prio_opacity_strength', 80):
                self.creator_move_arrow_prio_opacity_strength = os_val
                changed = True
        if prio_thickness_strength is not None:
            try:
                ts_val = max(10, min(100, int(prio_thickness_strength)))
            except (TypeError, ValueError):
                ts_val = 55
            if ts_val != getattr(self, 'creator_move_arrow_prio_thickness_strength', 55):
                self.creator_move_arrow_prio_thickness_strength = ts_val
                changed = True
        if changed:
            self._invalidate_snapshot()
            self._needs_full_board_paint = True
            self.update()

    def _draw_solution_arrow(self, painter, start, end, square_size):
        """Draws the customizable move-to-play arrow (color, opacity, thickness, shape style, optional white outline)."""
        if self.solution_arrow_opacity <= 0:
            return
        f1, r1 = chess.square_file(start), chess.square_rank(start)
        f2, r2 = chess.square_file(end), chess.square_rank(end)
        if self.flipped:
            r1, c1 = r1, 7 - f1
            r2, c2 = r2, 7 - f2
        else:
            r1, c1 = 7 - r1, f1
            r2, c2 = 7 - r2, f2

        x1, y1 = (c1 + 0.5) * square_size, (r1 + 0.5) * square_size
        x2, y2 = (c2 + 0.5) * square_size, (r2 + 0.5) * square_size

        t_scale = drawing_thickness_to_scale(getattr(self, 'solution_arrow_thickness', 50))
        st = getattr(self, 'solution_arrow_style', 'lichess')
        alpha = int(round(255 * (self.solution_arrow_opacity / 100.0)))
        base = self.solution_arrow_color
        fill_col = QColor(base.red(), base.green(), base.blue(), alpha)
        paint_styled_arrow(
            painter, x1, y1, x2, y2, fill_col, square_size,
            thickness_scale=t_scale, style=st,
            white_outline=bool(self.solution_arrow_outline),
            white_outline_width=getattr(self, 'solution_arrow_outline_width', 100),
        )

    def _paint_solution_ghost_piece(self, painter, square_size):
        """Draws a translucent ghost preview of the piece to move on its destination square."""
        info = self._get_solution_move_info()
        if not info:
            return
        from_sq, to_sq, promotion = info
        piece = self.board.piece_at(from_sq)
        if piece is None:
            return
        ghost_piece = chess.Piece(promotion, piece.color) if promotion else piece
        f, r = chess.square_file(to_sq), chess.square_rank(to_sq)
        col = 7 - f if self.flipped else f
        row = r if self.flipped else 7 - r

        is_capture = self.board.piece_at(to_sq) is not None
        painter.save()
        painter.setOpacity(0.32 if is_capture else 0.46)
        self.draw_piece(painter, ghost_piece, col, row, square_size)
        painter.restore()

    # ──────────────────────────────────────────────────────────────────────
    #   PAINT SYSTEM — Split into static board rendering + animation overlay
    # ──────────────────────────────────────────────────────────────────────

    def _paint_squares(self, painter, square_size):
        """Draws the 8x8 squares and last-move highlight."""
        painter.setPen(Qt.PenStyle.NoPen)
        for row in range(8):
            for col in range(8):
                brush = self._light_brush if (row + col) % 2 == 0 else self._dark_brush
                painter.setBrush(brush)
                painter.drawRect(QRectF(col * square_size, row * square_size, square_size, square_size))

        if self.last_move:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._highlight_brush)
            for sq in [self.last_move.from_square, self.last_move.to_square]:
                f, r = chess.square_file(sq), chess.square_rank(sq)
                rd, cd = (r if self.flipped else 7 - r), (7 - f if self.flipped else f)
                painter.drawRect(QRectF(cd * square_size, rd * square_size, square_size, square_size))

    def _paint_coordinates(self, painter, square_size):
        """Draws coordinates (rank numbers and file letters) with native font antialiasing."""
        painter.setPen(self._coord_color)
        pt_size = max(9, int(square_size / 6.0))
        cache_key = (pt_size, round(square_size, 2), self.flipped, self.padding)
        if getattr(self, '_coord_font_cache', None) is None or self._coord_font_cache[0] != cache_key:
            font = QFont(painter.font())
            font.setBold(True)
            font.setPointSize(pt_size)
            painter.setFont(font)
            fm = painter.fontMetrics()
            baseline_y = 8 * square_size + (self.padding + fm.ascent() - fm.descent()) / 2.0
            ranks = []
            files = []
            for i in range(8):
                rank_str = str(i + 1 if self.flipped else 8 - i)
                rank_rect = QRectF(-self.padding, i * square_size, self.padding - scale(5), square_size)
                ranks.append((rank_rect, rank_str))
                file_char = chr(ord('h') - i if self.flipped else ord('a') + i)
                x_center = (i + 0.5) * square_size - fm.horizontalAdvance(file_char) / 2.0
                files.append((QPointF(x_center, baseline_y), file_char))
            self._coord_font_cache = (cache_key, font, ranks, files)
        else:
            _, font, ranks, files = self._coord_font_cache
            painter.setFont(font)

        for rank_rect, rank_str in ranks:
            painter.drawText(rank_rect, Qt.AlignmentFlag.AlignCenter, rank_str)
        for file_pt, file_char in files:
            painter.drawText(file_pt, file_char)

    def _paint_board_base(self, painter, square_size):
        """Draws squares, last-move highlight, and coordinates."""
        self._paint_squares(painter, square_size)
        self._paint_coordinates(painter, square_size)

    def _draw_circle(self, painter, square, color, square_size):
        """Draws a clean, crisp hollow circle around the square/piece (ChessBase style)."""
        f, r = chess.square_file(square), chess.square_rank(square)
        rd, cd = (r if self.flipped else 7 - r), (7 - f if self.flipped else f)
        center_x = (cd + 0.5) * square_size
        center_y = (rd + 0.5) * square_size
        radius = square_size * 0.41
        pen_width = max(2.5, square_size * 0.055)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        style = getattr(self, 'drawing_highlight_style', 'frame')
        if style == 'fill':
            fill_col = QColor(color.red(), color.green(), color.blue(), max(15, int(round(color.alpha() * 0.55))))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill_col)
            painter.drawRect(QRectF(cd * square_size, rd * square_size, square_size, square_size))
        elif style == 'frame':
            pad = max(2.0, square_size * 0.05)
            rect = QRectF(cd * square_size + pad, rd * square_size + pad, square_size - 2 * pad, square_size - 2 * pad)
            fill_enabled = getattr(self, 'drawing_frame_fill_enabled', False)
            fill_op = getattr(self, 'drawing_frame_fill_opacity', 15)
            if fill_enabled and fill_op > 0:
                inner_alpha = int(round(255 * (fill_op / 100.0)))
                painter.setBrush(QColor(color.red(), color.green(), color.blue(), inner_alpha))
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, max(2.5, square_size * 0.065), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawRoundedRect(rect, square_size * 0.10, square_size * 0.10)
        else:
            pen = QPen(color, pen_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(center_x, center_y), radius, radius)
        painter.restore()

    def _paint_circles(self, painter, square_size, include_live_preview=True):
        """Draws square highlights on marked squares using active drawing palette, style, and highlight opacity."""
        hl_op = getattr(self, 'drawing_highlight_opacity', 100)
        palette = getattr(self, 'drawing_palette', 'modern')
        custom_cols = getattr(self, 'drawing_custom_colors', None)
        if hl_op > 0:
            for sq, color in self.user_highlights.items():
                resolved = resolve_drawing_palette_color(color, palette, hl_op, custom_colors=custom_cols)
                self._draw_circle(painter, sq, resolved, square_size)

            # Live preview highlight while holding right-click without drag
            if (include_live_preview and self.is_drawing and self.drawing_start_sq is not None 
                    and self.drawing_current_sq == self.drawing_start_sq 
                    and self.drawing_highlight_color is not None):
                resolved = resolve_drawing_palette_color(self.drawing_highlight_color, palette, hl_op, custom_colors=custom_cols)
                self._draw_circle(painter, self.drawing_start_sq, resolved, square_size)

    def _paint_pieces(self, painter, square_size, skip_square=None, skip_squares=None):
        """Draws all pieces, optionally skipping one or more squares (e.g. animating piece origins)."""
        for sq, piece in self.board.piece_map().items():
            if skip_square is not None and sq == skip_square:
                continue
            if skip_squares and sq in skip_squares:
                continue
            if self.drag_start_square == sq and self.dragging_piece:
                continue
            f = chess.square_file(sq)
            r = chess.square_rank(sq)
            col = 7 - f if self.flipped else f
            row = r if self.flipped else 7 - r
            self.draw_piece(painter, piece, col, row, square_size)

    def _resolve_opaque_bg_color(self) -> QColor:
        """Returns the exact opaque background color behind the board widget for WA_OpaquePaintEvent."""
        parent = self.parentWidget()
        if parent is not None and parent.objectName() == "BoardPanel":
            try:
                from opening_fenix.gui.styles import COLORS
                base = QColor(COLORS.get("beige", "#fdf6e3"))
                glass = COLORS.get("glass_bg", "")
                if glass.startswith("rgba(") and glass.endswith(")"):
                    parts = [p.strip() for p in glass[5:-1].split(",")]
                    if len(parts) == 4:
                        r, g, b, a = int(parts[0]), int(parts[1]), int(parts[2]), float(parts[3])
                        inv = 1.0 - a
                        return QColor(
                            int(round(r * a + base.red() * inv)),
                            int(round(g * a + base.green() * inv)),
                            int(round(b * a + base.blue() * inv)),
                            255,
                        )
                c = QColor(glass)
                if c.isValid():
                    c.setAlpha(255)
                    return c
                return base
            except Exception:
                pass
        c = self.palette().color(self.backgroundRole())
        c.setAlpha(255)
        return c

    def _ensure_squares_pixmap(self, w_px, h_px, dpr, rem_dx_phys, rem_dy_phys, x_offset, y_offset, square_size):
        """Caches the static opaque 8x8 checkerboard squares layer so snapshots avoid 64 rect fills per move."""
        bg_color = self._resolve_opaque_bg_color()
        key = (
            w_px, h_px, round(dpr, 4),
            round(rem_dx_phys, 4), round(rem_dy_phys, 4),
            round(x_offset, 4), round(y_offset, 4), round(square_size, 4),
            self.light_color.rgba(), self.dark_color.rgba(),
            bg_color.rgba(),
        )
        if self._squares_pixmap is not None and self._squares_pixmap_key == key:
            return self._squares_pixmap

        sq_pm = QPixmap(w_px, h_px)
        sq_pm.setDevicePixelRatio(dpr)
        sq_pm.fill(bg_color)
        p = QPainter(sq_pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(rem_dx_phys / dpr + x_offset, rem_dy_phys / dpr + y_offset)
        p.setPen(Qt.PenStyle.NoPen)
        for row in range(8):
            for col in range(8):
                p.setBrush(self._light_brush if (row + col) % 2 == 0 else self._dark_brush)
                p.drawRect(QRectF(col * square_size, row * square_size, square_size, square_size))
        p.end()

        self._squares_pixmap = sq_pm
        self._squares_pixmap_key = key
        return sq_pm

    def _build_board_snapshot(self, rem_dx_phys=None, rem_dy_phys=None):
        """
        Renders the static board elements (squares, last-move highlight,
        stationary pieces, user circles, and arrows) to a high-resolution off-screen QPixmap.
        Uses incremental square-patching when only a few squares changed (e.g. piece slides
        without overlays), avoiding a full 32-piece redraw and transparent buffer clear per move.
        Aligns sub-pixel deviceTransform phase (rem_dx_phys, rem_dy_phys) with the parent window
        backing store to guarantee 0-pixel shift/tremble across all widget positions and High-DPI factors.
        """
        if self.width() <= 0 or self.height() <= 0:
            return None
        dpr = self.devicePixelRatioF()
        if rem_dx_phys is None or rem_dy_phys is None:
            win = self.window()
            if win is not None and win is not self:
                pos = self.mapTo(win, QPoint(0, 0))
                dev_dx = pos.x() * dpr
                dev_dy = pos.y() * dpr
                rem_dx_phys = dev_dx - round(dev_dx)
                rem_dy_phys = dev_dy - round(dev_dy)
            else:
                rem_dx_phys = 0.0
                rem_dy_phys = 0.0

        w_px = max(1, round(self.width() * dpr)) + 2
        h_px = max(1, round(self.height() * dpr)) + 2
        buf = self._snapshot_buffer
        buf_reallocated = False
        if buf is None or buf.width() != w_px or buf.height() != h_px or abs(buf.devicePixelRatio() - dpr) > 1e-4:
            buf = QPixmap(w_px, h_px)
            buf.setDevicePixelRatio(dpr)
            self._snapshot_buffer = buf
            buf_reallocated = True
        snapshot = buf

        side, square_size, x_offset, y_offset = self.get_metrics()
        self._update_pixmap_cache(square_size)
        squares_pm = self._ensure_squares_pixmap(
            w_px, h_px, dpr, rem_dx_phys, rem_dy_phys, x_offset, y_offset, square_size
        )

        skip_square = None
        skip_squares = None
        if self.animating_piece_data:
            skip_square = self.animating_piece_data['from_square']
            if 'rook_from_square' in self.animating_piece_data:
                skip_squares = {skip_square, self.animating_piece_data['rook_from_square']}
        elif self.dragging_piece is not None:
            skip_square = self.drag_start_square

        phase_key = (round(rem_dx_phys, 4), round(rem_dy_phys, 4))
        active_sel = self._get_active_selection_square(include_drag=True)
        legal_targets = {}
        if self.show_legal_moves and not self.is_animating and active_sel is not None:
            for move in self.board.legal_moves:
                if move.from_square == active_sel and move.to_square not in legal_targets:
                    legal_targets[move.to_square] = self.board.is_capture(move)
        new_has_overlays = bool(
            self.hint_arrow
            or self.explorer_arrows
            or self.user_arrows
            or self.user_highlights
            or self._get_solution_move_info()
        )

        new_pieces = {}
        for sq, piece in self.board.piece_map().items():
            if skip_square is not None and sq == skip_square:
                continue
            if skip_squares and sq in skip_squares:
                continue
            if self.drag_start_square == sq and self.dragging_piece:
                continue
            new_pieces[sq] = piece
        new_pieces_sig = {sq: (p.piece_type, p.color) for sq, p in new_pieces.items()}

        meta = getattr(self, '_snapshot_meta', None)
        can_patch = (
            meta is not None
            and not buf_reallocated
            and meta['key'] == (w_px, h_px, round(dpr, 4), self.flipped, self.size(), phase_key, self._squares_pixmap_key)
            and not meta['has_overlays']
            and not new_has_overlays
        )

        tx = rem_dx_phys / dpr + x_offset
        ty = rem_dy_phys / dpr + y_offset

        patched = False
        if can_patch:
            old_pieces_sig = meta['pieces_sig']
            old_last_move = meta['last_move']
            old_selected_sq = meta['selected_sq']
            old_legal_targets = meta.get('legal_targets', {})

            dirty_squares = set()
            for sq in (old_pieces_sig.keys() | new_pieces_sig.keys()):
                if old_pieces_sig.get(sq) != new_pieces_sig.get(sq):
                    dirty_squares.add(sq)
            for sq in (old_legal_targets.keys() | legal_targets.keys()):
                if old_legal_targets.get(sq) != legal_targets.get(sq):
                    dirty_squares.add(sq)
            if old_last_move != self.last_move:
                if old_last_move is not None:
                    dirty_squares.add(old_last_move.from_square)
                    dirty_squares.add(old_last_move.to_square)
                if self.last_move is not None:
                    dirty_squares.add(self.last_move.from_square)
                    dirty_squares.add(self.last_move.to_square)
            if old_selected_sq != active_sel:
                if old_selected_sq is not None:
                    dirty_squares.add(old_selected_sq)
                if active_sel is not None:
                    dirty_squares.add(active_sel)

            if len(dirty_squares) <= 32:
                if dirty_squares:
                    painter = QPainter(snapshot)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.translate(tx, ty)
                    lm_sqs = (self.last_move.from_square, self.last_move.to_square) if self.last_move else ()
                    for sq in dirty_squares:
                        f = chess.square_file(sq)
                        r = chess.square_rank(sq)
                        col = 7 - f if self.flipped else f
                        row = r if self.flipped else 7 - r
                        sq_rect = QRectF(col * square_size, row * square_size, square_size, square_size)
                        painter.save()
                        painter.setClipRect(sq_rect)
                        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                        painter.drawPixmap(QPointF(-tx, -ty), squares_pm)
                        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
                        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                        painter.setPen(Qt.PenStyle.NoPen)
                        if sq in lm_sqs:
                            painter.setBrush(self._highlight_brush)
                            painter.drawRect(sq_rect)
                        if sq == active_sel:
                            painter.setBrush(self._highlight_brush)
                            painter.drawRect(sq_rect)
                        if sq in new_pieces:
                            self.draw_piece(painter, new_pieces[sq], col, row, square_size)
                        if sq in legal_targets:
                            self._paint_single_legal_dot(painter, sq, legal_targets[sq], square_size)
                        painter.restore()
                    painter.end()
                patched = True

        if not patched:
            if buf_reallocated or snapshot.hasAlphaChannel():
                snapshot.fill(self._resolve_opaque_bg_color())
            painter = QPainter(snapshot)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawPixmap(QPointF(0.0, 0.0), squares_pm)

            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.translate(tx, ty)
            if self.last_move:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self._highlight_brush)
                for sq in [self.last_move.from_square, self.last_move.to_square]:
                    f, r = chess.square_file(sq), chess.square_rank(sq)
                    rd, cd = (r if self.flipped else 7 - r), (7 - f if self.flipped else f)
                    painter.drawRect(QRectF(cd * square_size, rd * square_size, square_size, square_size))
            self._paint_selected_square(painter, square_size)
            self._paint_pieces(painter, square_size, skip_square=skip_square, skip_squares=skip_squares)
            self._paint_solution_ghost_piece(painter, square_size)
            self._paint_legal_move_dots(painter, square_size)
            self._paint_circles(painter, square_size, include_live_preview=False)
            self._paint_arrows(painter, square_size, include_live_preview=False)
            painter.end()

        self._snapshot_meta = {
            'key': (w_px, h_px, round(dpr, 4), self.flipped, self.size(), phase_key, self._squares_pixmap_key),
            'pieces_sig': new_pieces_sig,
            'last_move': self.last_move,
            'selected_sq': active_sel,
            'legal_targets': legal_targets,
            'has_overlays': new_has_overlays,
        }
        self._snapshot_flipped = self.flipped
        self._snapshot_size = self.size()
        self._snapshot_phase = phase_key
        self._snapshot_skip_sq = skip_square
        self._snapshot_selected_sq = active_sel
        self._snapshot_show_legal = self.show_legal_moves
        return snapshot

    def _paint_selected_square(self, painter, square_size):
        """Highlights the currently selected or dragged piece square."""
        active_sq = self._get_active_selection_square(include_drag=True)
        if active_sq is None:
            return
        f, r = chess.square_file(active_sq), chess.square_rank(active_sq)
        rd, cd = (r if self.flipped else 7 - r), (7 - f if self.flipped else f)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._highlight_brush)
        painter.drawRect(QRectF(cd * square_size, rd * square_size, square_size, square_size))
        painter.restore()

    def _paint_single_legal_dot(self, painter, target_sq, is_cap, square_size):
        """Draws a single legal-move dot or capture ring on target_sq."""
        f, r = chess.square_file(target_sq), chess.square_rank(target_sq)
        rd, cd = (r if self.flipped else 7 - r), (7 - f if self.flipped else f)
        cx = (cd + 0.5) * square_size
        cy = (rd + 0.5) * square_size
        if is_cap:
            ring_radius = square_size * 0.42
            ring_width = max(2.5, square_size * 0.085)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(0, 0, 0, 68), ring_width))
            painter.drawEllipse(QPointF(cx, cy), ring_radius, ring_radius)
        else:
            dot_radius = square_size * 0.16
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 62))
            painter.drawEllipse(QPointF(cx, cy), dot_radius, dot_radius)

    def _paint_legal_move_dots(self, painter, square_size):
        """Draws Lichess/Chess.com-style legal move dots (empty squares) and capture rings."""
        if not self.show_legal_moves or self.is_animating:
            return
        active_sq = self._get_active_selection_square(include_drag=True)
        if active_sq is None:
            return

        targets = {}  # target_sq -> is_capture
        for move in self.board.legal_moves:
            if move.from_square == active_sq:
                if move.to_square not in targets:
                    targets[move.to_square] = self.board.is_capture(move)

        if not targets:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for target_sq, is_cap in targets.items():
            self._paint_single_legal_dot(painter, target_sq, is_cap, square_size)
        painter.restore()

    def _paint_arrows(self, painter, square_size, include_live_preview=True):
        """Draws all arrows (hint, explorer, user, then high-contrast solution arrow on top)."""
        if self.hint_arrow:
            if isinstance(self.hint_arrow, chess.Move):
                self._draw_arrow(painter, self.hint_arrow.from_square, self.hint_arrow.to_square, QColor(20, 60, 150, 120), square_size)
            elif isinstance(self.hint_arrow, (tuple, list)) and len(self.hint_arrow) >= 2:
                self._draw_arrow(painter, self.hint_arrow[0], self.hint_arrow[1], QColor(20, 60, 150, 120), square_size)
        cma_style = getattr(self, 'creator_move_arrow_style', 'lichess')
        cma_outline = bool(getattr(self, 'creator_move_arrow_outline', False))
        cma_outline_w = getattr(self, 'creator_move_arrow_outline_width', 100)
        cma_default_t = drawing_thickness_to_scale(getattr(self, 'creator_move_arrow_thickness', 50))
        for item in self.explorer_arrows:
            if isinstance(item, (tuple, list)):
                if len(item) == 2:
                    move_or_from, color_or_to = item
                    if isinstance(move_or_from, chess.Move):
                        c = color_or_to if isinstance(color_or_to, QColor) else QColor(color_or_to)
                        self._draw_arrow(
                            painter, move_or_from.from_square, move_or_from.to_square, c, square_size,
                            thickness_scale=cma_default_t, style=cma_style,
                            white_outline=cma_outline, white_outline_width=cma_outline_w,
                        )
                    else:
                        self._draw_arrow(
                            painter, move_or_from, color_or_to, QColor(59, 130, 246, 180), square_size,
                            thickness_scale=cma_default_t, style=cma_style,
                            white_outline=cma_outline, white_outline_width=cma_outline_w,
                        )
                elif len(item) >= 3:
                    if isinstance(item[0], chess.Move):
                        mv = item[0]
                        c = item[1] if isinstance(item[1], QColor) else QColor(item[1])
                        t_sc = float(item[2]) if item[2] is not None else cma_default_t
                        self._draw_arrow(
                            painter, mv.from_square, mv.to_square, c, square_size,
                            thickness_scale=t_sc, style=cma_style,
                            white_outline=cma_outline, white_outline_width=cma_outline_w,
                        )
                    else:
                        f_sq, t_sq = item[0], item[1]
                        c = item[2] if isinstance(item[2], QColor) else QColor(59, 130, 246, 180)
                        self._draw_arrow(
                            painter, f_sq, t_sq, c, square_size,
                            thickness_scale=cma_default_t, style=cma_style,
                            white_outline=cma_outline, white_outline_width=cma_outline_w,
                        )

        # 4. User-drawn / Creator arrows (with active palette, style, opacity & non-linear thickness)
        arr_op = getattr(self, 'drawing_arrow_opacity', 100)
        palette = getattr(self, 'drawing_palette', 'modern')
        custom_cols = getattr(self, 'drawing_custom_colors', None)
        t_scale = drawing_thickness_to_scale(getattr(self, 'drawing_arrow_thickness', 7))
        d_style = getattr(self, 'drawing_arrow_style', 'lichess')
        if arr_op > 0:
            for (from_sq, to_sq), color in self.user_arrows.items():
                resolved = resolve_drawing_palette_color(color, palette, arr_op, custom_colors=custom_cols)
                self._draw_arrow(painter, from_sq, to_sq, resolved, square_size, thickness_scale=t_scale, style=d_style)

        # 5. Required move-to-play arrow drawn ON TOP with high-contrast white halo
        sol_info = self._get_solution_move_info()
        if sol_info:
            self._draw_solution_arrow(painter, sol_info[0], sol_info[1], square_size)

        # 6. Live preview arrow while dragging
        if (include_live_preview and arr_op > 0 and self.is_drawing and self.drawing_start_sq is not None 
                and self.drawing_current_sq is not None 
                and self.drawing_start_sq != self.drawing_current_sq 
                and self.drawing_color is not None):
            resolved = resolve_drawing_palette_color(self.drawing_color, palette, arr_op, custom_colors=custom_cols)
            self._draw_arrow(painter, self.drawing_start_sq, self.drawing_current_sq, resolved, square_size, thickness_scale=t_scale, style=d_style)

    def _paint_live_drawing_preview(self, painter, square_size):
        """Draws only the active right-click preview highlight or arrow over a cached snapshot."""
        if not self.is_drawing or self.drawing_start_sq is None or self.drawing_current_sq is None:
            return
        palette = getattr(self, 'drawing_palette', 'modern')
        custom_cols = getattr(self, 'drawing_custom_colors', None)
        if self.drawing_current_sq == self.drawing_start_sq:
            hl_op = getattr(self, 'drawing_highlight_opacity', 100)
            if self.drawing_highlight_color is not None and hl_op > 0:
                resolved = resolve_drawing_palette_color(self.drawing_highlight_color, palette, hl_op, custom_colors=custom_cols)
                self._draw_circle(painter, self.drawing_start_sq, resolved, square_size)
        elif self.drawing_color is not None:
            arr_op = getattr(self, 'drawing_arrow_opacity', 100)
            if arr_op > 0:
                t_scale = drawing_thickness_to_scale(getattr(self, 'drawing_arrow_thickness', 7))
                d_style = getattr(self, 'drawing_arrow_style', 'lichess')
                resolved = resolve_drawing_palette_color(self.drawing_color, palette, arr_op, custom_colors=custom_cols)
                self._draw_arrow(painter, self.drawing_start_sq, self.drawing_current_sq, resolved, square_size, thickness_scale=t_scale, style=d_style)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        
        side, square_size, x_offset, y_offset = self.get_metrics()
        self._update_pixmap_cache(square_size)
        
        is_drag = self.dragging_piece is not None
        is_anim = bool(self.is_animating and self.animating_piece_data)
        is_draw = bool(self.is_drawing)

        if is_anim or is_drag or is_draw:
            # High-performance 2-draw-call pipeline for animations, piece dragging, and arrow drawing:
            # 1. Blit pre-rendered static board snapshot (squares + stationary pieces + annotations)
            dt = painter.deviceTransform()
            dpr = dt.m11() if dt.m11() > 0 else self.devicePixelRatioF()
            dev_dx, dev_dy = dt.dx(), dt.dy()
            rem_dx_phys = dev_dx - round(dev_dx)
            rem_dy_phys = dev_dy - round(dev_dy)
            phase_key = (round(rem_dx_phys, 4), round(rem_dy_phys, 4))
            expected_skip_sq = (
                self.animating_piece_data['from_square'] if is_anim else (self.drag_start_square if is_drag else None)
            )

            expected_selected_sq = self._get_active_selection_square(include_drag=True)
            if (self._board_snapshot is None or
                getattr(self, '_snapshot_flipped', None) != self.flipped or
                getattr(self, '_snapshot_size', None) != self.size() or
                getattr(self, '_snapshot_phase', None) != phase_key or
                getattr(self, '_snapshot_skip_sq', None) != expected_skip_sq or
                getattr(self, '_snapshot_selected_sq', None) != expected_selected_sq or
                getattr(self, '_snapshot_show_legal', None) != self.show_legal_moves):
                self._board_snapshot = self._build_board_snapshot(rem_dx_phys, rem_dy_phys)

            if self._board_snapshot is not None:
                ox = -rem_dx_phys / dpr
                oy = -rem_dy_phys / dpr
                clip_rect = event.rect() if event is not None else QRect()
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                if (
                    not clip_rect.isEmpty()
                    and (clip_rect.width() < self.width() - 2 or clip_rect.height() < self.height() - 2)
                ):
                    r = clip_rect.adjusted(-1, -1, 1, 1).intersected(self.rect())
                    t_rect = QRectF(r)
                    s_rect = QRectF(
                        (t_rect.x() - ox) * dpr,
                        (t_rect.y() - oy) * dpr,
                        t_rect.width() * dpr,
                        t_rect.height() * dpr,
                    )
                    painter.drawPixmap(t_rect, self._board_snapshot, s_rect)
                else:
                    painter.drawPixmap(QPointF(ox, oy), self._board_snapshot)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                needs_coords = (
                    clip_rect.isEmpty()
                    or clip_rect.left() < int(math.ceil(x_offset)) + 1
                    or clip_rect.bottom() >= int(math.floor(y_offset + side)) - 1
                )
                painter.translate(x_offset, y_offset)
                if needs_coords:
                    self._paint_coordinates(painter, square_size)
                if is_draw:
                    self._paint_live_drawing_preview(painter, square_size)
            else:
                skip_sq_fallback = expected_skip_sq
                skip_squares = {skip_sq_fallback} if skip_sq_fallback is not None else None
                if is_anim and 'rook_from_square' in self.animating_piece_data and skip_squares is not None:
                    skip_squares.add(self.animating_piece_data['rook_from_square'])
                painter.translate(x_offset, y_offset)
                self._paint_board_base(painter, square_size)
                self._paint_pieces(painter, square_size, skip_square=skip_sq_fallback, skip_squares=skip_squares)
                self._paint_solution_ghost_piece(painter, square_size)
                self._paint_circles(painter, square_size)
                self._paint_arrows(painter, square_size)

            # 2. Draw moving piece(s) at interpolated position
            if is_anim:
                self._anim_frame_pending = False
                self._anim_frame_times.append(time.perf_counter())
                d = self.animating_piece_data
                p = d['progress']
                cur_col = d['start_col'] + (d['end_col'] - d['start_col']) * p
                cur_row = d['start_row'] + (d['end_row'] - d['start_row']) * p
                lift = math.sin(p * math.pi) if self.enable_piece_lift else 0.0
                scale_factor = 1.0 + (0.15 * lift)
                self.draw_piece(painter, d['piece'], cur_col, cur_row, square_size, scale_factor=scale_factor)

                if 'rook_piece' in d:
                    rp = d.get('rook_progress', 0.0)
                    r_col = d['rook_start_col'] + (d['rook_end_col'] - d['rook_start_col']) * rp
                    r_row = d['rook_start_row'] + (d['rook_end_row'] - d['rook_start_row']) * rp
                    r_lift = math.sin(rp * math.pi) if self.enable_piece_lift else 0.0
                    r_scale = 1.0 + (0.15 * r_lift)
                    self.draw_piece(painter, d['rook_piece'], r_col, r_row, square_size, scale_factor=r_scale)

                if self._last_anim_dirty_rect is None or self._last_anim_dirty_rect.isEmpty():
                    self._last_anim_dirty_rect = self._get_anim_dirty_rect()

        else:
            # Fast idle rendering: reuse cached 8x8 checkerboard pixmap instead of 64 rect fills
            dt = painter.deviceTransform()
            dpr = dt.m11() if dt.m11() > 0 else self.devicePixelRatioF()
            dev_dx, dev_dy = dt.dx(), dt.dy()
            rem_dx_phys = dev_dx - round(dev_dx)
            rem_dy_phys = dev_dy - round(dev_dy)
            w_px = max(1, round(self.width() * dpr)) + 2
            h_px = max(1, round(self.height() * dpr)) + 2
            squares_pm = self._ensure_squares_pixmap(
                w_px, h_px, dpr, rem_dx_phys, rem_dy_phys, x_offset, y_offset, square_size
            )
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawPixmap(QPointF(-rem_dx_phys / dpr, -rem_dy_phys / dpr), squares_pm)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.translate(x_offset, y_offset)
            if self.last_move:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self._highlight_brush)
                for sq in [self.last_move.from_square, self.last_move.to_square]:
                    f, r = chess.square_file(sq), chess.square_rank(sq)
                    rd, cd = (r if self.flipped else 7 - r), (7 - f if self.flipped else f)
                    painter.drawRect(QRectF(cd * square_size, rd * square_size, square_size, square_size))
            self._paint_selected_square(painter, square_size)
            self._paint_coordinates(painter, square_size)
            self._paint_pieces(painter, square_size, skip_square=None)
            self._paint_solution_ghost_piece(painter, square_size)
            self._paint_legal_move_dots(painter, square_size)
            self._paint_circles(painter, square_size)
            self._paint_arrows(painter, square_size)

        if is_drag:
            self._drag_frame_pending = False
            self._last_painted_drag_rect = self._get_drag_dirty_rect()
            # Draw dragged piece snapped to device pixels with native-DPR blit (no bilinear cost)
            dpr_drag = self.devicePixelRatioF()
            mx = (self.mouse_pos.x() - x_offset) - square_size / 2.0
            my = (self.mouse_pos.y() - y_offset) - square_size / 2.0
            mx = round(mx * dpr_drag) / dpr_drag
            my = round(my * dpr_drag) / dpr_drag
            key = PIECE_KEY_MAP.get((self.dragging_piece.piece_type, self.dragging_piece.color))
            if key and key in self.piece_pixmaps:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.drawPixmap(QPointF(mx, my), self.piece_pixmaps[key])
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if getattr(self, 'corner_resize_enabled', False):
            clip_r = event.rect() if event is not None else QRect()
            grip_r = self._get_corner_grip_rect().adjusted(-4, -4, 4, 4).toAlignedRect()
            if clip_r.isEmpty() or clip_r.intersects(grip_r):
                painter.resetTransform()
                self._paint_corner_resize_grip(painter)

        if self.debug_anim:
            painter.resetTransform()
            self._paint_debug_overlay(painter)

        if event is None or (
            event.rect().width() >= max(1, self.width() - 2)
            and event.rect().height() >= max(1, self.height() - 2)
        ):
            self._needs_full_board_paint = False
            self._last_painted_flipped = self.flipped

    def get_screen_refresh_rate(self):
        """
        Detects the highest hardware refresh rate (Hz) across all connected displays.
        Also queries Windows 11 DRR virtual refresh rate so dynamic refresh displays report
        their true peak Hz. Falls back to widget/window/primary screen or 60Hz if unavailable.
        """
        try:
            rate = 0.0
            # 1. Check all connected screens and pick the highest refresh rate
            screens = QGuiApplication.screens()
            for scr in screens:
                if scr is not None:
                    r = float(scr.refreshRate())
                    if r > rate:
                        rate = r

            # 2. Fallback to widget/window/primary screen if screens() gave no positive rate
            if rate <= 0.0:
                target_screen = None
                if hasattr(self, 'screen') and self.screen():
                    target_screen = self.screen()
                if not target_screen:
                    win = self.window()
                    if win:
                        if hasattr(win, 'screen') and win.screen():
                            target_screen = win.screen()
                        elif hasattr(win, 'windowHandle') and win.windowHandle() and win.windowHandle().screen():
                            target_screen = win.windowHandle().screen()
                if not target_screen:
                    from PyQt6.QtWidgets import QApplication
                    target_screen = QApplication.primaryScreen()
                if target_screen and target_screen.refreshRate() > 0:
                    rate = float(target_screen.refreshRate())

            # 3. On Windows, always query Win32 DRR virtual refresh rate and keep the max
            if sys.platform == "win32":
                drr_rate = self._get_win32_virtual_refresh_rate()
                if drr_rate and float(drr_rate) > rate:
                    rate = float(drr_rate)

            if rate > 0.0:
                return min(360, max(30, int(round(rate))))
        except Exception:
            pass
        return 60

    @staticmethod
    def _get_win32_virtual_refresh_rate():
        """
        Queries Windows 11 QueryDisplayConfig with QDC_VIRTUAL_REFRESH_RATE_AWARE (0x40)
        so displays with 'Dynamic Refresh Rate' (60Hz or 120Hz) report their true 120Hz+ target rate
        instead of the 60Hz base divider rate returned to legacy EnumDisplaySettingsW / QScreen.
        """
        if sys.platform != "win32":
            return None
        try:
            from ctypes import wintypes

            class _LUID(ctypes.Structure):
                _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

            class _RATIONAL(ctypes.Structure):
                _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]

            class _2DREGION(ctypes.Structure):
                _fields_ = [("cx", wintypes.UINT), ("cy", wintypes.UINT)]

            class _VIDEO_SIGNAL_INFO(ctypes.Structure):
                _fields_ = [
                    ("pixelRate", ctypes.c_uint64),
                    ("hSyncFreq", _RATIONAL),
                    ("vSyncFreq", _RATIONAL),
                    ("activeSize", _2DREGION),
                    ("totalSize", _2DREGION),
                    ("videoStandard", wintypes.UINT),
                    ("scanLineOrdering", wintypes.UINT),
                ]

            class _PATH_INFO(ctypes.Structure):
                _fields_ = [("raw", ctypes.c_byte * 72)]

            class _MODE_INFO(ctypes.Structure):
                _fields_ = [
                    ("infoType", wintypes.UINT),
                    ("id", wintypes.UINT),
                    ("adapterId", _LUID),
                    ("targetVideoSignalInfo", _VIDEO_SIGNAL_INFO),
                ]

            flags = 0x00000002 | 0x00000040  # QDC_ONLY_ACTIVE_PATHS | QDC_VIRTUAL_REFRESH_RATE_AWARE
            num_paths = wintypes.UINT(0)
            num_modes = wintypes.UINT(0)
            if ctypes.windll.user32.GetDisplayConfigBufferSizes(flags, ctypes.byref(num_paths), ctypes.byref(num_modes)) != 0:
                return None
            paths = (_PATH_INFO * num_paths.value)()
            modes = (_MODE_INFO * num_modes.value)()
            if ctypes.windll.user32.QueryDisplayConfig(flags, ctypes.byref(num_paths), paths, ctypes.byref(num_modes), modes, None) != 0:
                return None
            max_hz = 0.0
            for i in range(num_modes.value):
                if modes[i].infoType == 2:  # DISPLAYCONFIG_MODE_INFO_TYPE_TARGET
                    vs = modes[i].targetVideoSignalInfo.vSyncFreq
                    if vs.Denominator > 0:
                        hz = float(vs.Numerator) / float(vs.Denominator)
                        if 30.0 <= hz <= 360.0 and hz > max_hz:
                            max_hz = hz
            return int(round(max_hz)) if max_hz > 0 else None
        except Exception:
            return None

    def _paint_debug_overlay(self, painter):
        """Draws a sleek debug stats overlay showing FPS, frame count, and timing info."""
        painter.save()
        painter.resetTransform()
        
        text = "ANIM DEBUG | Idle"
        if self.is_animating:
            frames = len(self._anim_frame_times)
            elapsed = (time.perf_counter() - self._anim_start_time) * 1000.0
            fps = (frames / (elapsed / 1000.0)) if elapsed > 0 else 0
            lift_str = "Arcade (+15%)" if self.enable_piece_lift else "Lichess Flat (1.0x)"
            text = f"ANIMATING... | {fps:.1f} FPS ({self.target_fps}Hz Display) | {frames} Frames | {elapsed:.0f} ms | Mode: {lift_str}"
        elif self._last_anim_stats:
            s = self._last_anim_stats
            lift_str = "Arcade (+15%)" if self.enable_piece_lift else "Lichess Flat (1.0x)"
            text = f"LAST MOVE: {s['fps']:.1f} FPS ({self.target_fps}Hz Display) | {s['frames']} Frames in {s['ms']:.0f} ms | Mode: {lift_str}"

        font = painter.font()
        font.setPixelSize(scale(12))
        font.setBold(True)
        painter.setFont(font)
        
        fm = painter.fontMetrics()
        w = fm.horizontalAdvance(text) + scale(16)
        h = fm.height() + scale(8)
        rect = QRectF(self.width() - w - scale(8), scale(8), w, h)
        
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 180))
        painter.drawRoundedRect(rect, 4, 4)
        
        painter.setPen(QColor("#00ffcc") if self.is_animating else QColor("#e0e0e0"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def _col_row_widget_rect(self, col: float, row: float, square_size: float, x_offset: float, y_offset: float, pad: int) -> QRect:
        """Converts board (col, row) coordinates into a widget-space dirty rectangle."""
        x = int(math.floor(x_offset + col * square_size)) - pad
        y = int(math.floor(y_offset + row * square_size)) - pad
        sz = int(math.ceil(square_size)) + pad * 2
        return QRect(x, y, sz, sz)

    def _get_anim_dirty_rect(self) -> QRect:
        """Computes the tight widget-space bounding rectangle of currently animating piece(s)."""
        if not self.animating_piece_data:
            return QRect()
        _, square_size, x_offset, y_offset = self.get_metrics()
        d = self.animating_piece_data
        p = d['progress']
        cur_col = d['start_col'] + (d['end_col'] - d['start_col']) * p
        cur_row = d['start_row'] + (d['end_row'] - d['start_row']) * p
        pad = max(6, int(math.ceil(square_size * (0.12 if self.enable_piece_lift else 0.04))))
        rect = self._col_row_widget_rect(cur_col, cur_row, square_size, x_offset, y_offset, pad)
        if 'rook_piece' in d:
            rp = d.get('rook_progress', 0.0)
            r_col = d['rook_start_col'] + (d['rook_end_col'] - d['rook_start_col']) * rp
            r_row = d['rook_start_row'] + (d['rook_end_row'] - d['rook_start_row']) * rp
            rect = rect.united(self._col_row_widget_rect(r_col, r_row, square_size, x_offset, y_offset, pad))
        return rect.intersected(self.rect())

    def _get_drag_dirty_rect(self) -> QRect:
        """Computes the tight widget-space bounding rectangle of the dragged piece."""
        _, square_size, _, _ = self.get_metrics()
        pad = 6
        x = int(math.floor(self.mouse_pos.x() - square_size / 2.0)) - pad
        y = int(math.floor(self.mouse_pos.y() - square_size / 2.0)) - pad
        sz = int(math.ceil(square_size)) + pad * 2
        return QRect(x, y, sz, sz).intersected(self.rect())

    def _square_widget_rect(self, sq: int, pad: int = 6) -> QRect:
        """Computes the widget-space bounding rectangle of a single board square."""
        _, square_size, x_offset, y_offset = self.get_metrics()
        f = chess.square_file(sq)
        r = chess.square_rank(sq)
        col = 7 - f if self.flipped else f
        row = r if self.flipped else 7 - r
        return self._col_row_widget_rect(col, row, square_size, x_offset, y_offset, pad).intersected(self.rect())

    def start_piece_slide(self, piece, from_square, to_square, move, duration_override=None):
        slide_call_time = time.perf_counter()
        prev_last_move = self.last_move
        is_castling = bool(move and self.board.is_castling(move))
        king_to_sq = to_square
        rook_data = None

        if is_castling:
            rank = chess.square_rank(from_square)
            is_ks = self.board.is_kingside_castling(move)
            king_to_sq = chess.square(6 if is_ks else 2, rank)
            rook_to_sq = chess.square(5 if is_ks else 3, rank)
            target_p = self.board.piece_at(to_square)
            if target_p and target_p.piece_type == chess.ROOK and target_p.color == piece.color:
                rook_from_sq = to_square
            else:
                rook_from_sq = chess.square(7 if is_ks else 0, rank)
            rook_piece = self.board.piece_at(rook_from_sq) or chess.Piece(chess.ROOK, piece.color)
            rff, rfr = chess.square_file(rook_from_sq), chess.square_rank(rook_from_sq)
            rtf, rtr = chess.square_file(rook_to_sq), chess.square_rank(rook_to_sq)
            if self.flipped:
                rsc, rsr, rec, rer = 7 - rff, rfr, 7 - rtf, rtr
            else:
                rsc, rsr, rec, rer = rff, 7 - rfr, rtf, 7 - rtr
            rook_data = {
                'rook_piece': rook_piece,
                'rook_from_square': rook_from_sq,
                'rook_to_square': rook_to_sq,
                'rook_start_col': rsc,
                'rook_start_row': rsr,
                'rook_end_col': rec,
                'rook_end_row': rer,
                'rook_progress': 0.0,
            }

        ff, fr = chess.square_file(from_square), chess.square_rank(from_square)
        tf, tr = chess.square_file(king_to_sq), chess.square_rank(king_to_sq)
        if self.flipped: sc, sr, ec, er = 7 - ff, fr, 7 - tf, tr
        else: sc, sr, ec, er = ff, 7 - fr, tf, 7 - tr
        
        if not hasattr(self, 'anim_duration') or not hasattr(self, 'timer_interval') or not hasattr(self, '_duration_lut'):
            self.update_animation_metrics()

        # O(1) instant precomputed distance duration lookup
        dx = abs(sc - ec)
        dy = abs(sr - er)
        self.anim_duration = duration_override if duration_override is not None else self._duration_lut.get((dx, dy), self.anim_duration)
            
        self.animating_piece_data = {'piece': piece, 'from_square': from_square, 'to_square': king_to_sq, 'start_col': sc, 'start_row': sr, 'end_col': ec, 'end_row': er, 'progress': 0.0, 'move': move}
        if rook_data:
            self.animating_piece_data.update(rook_data)
        self.last_move = move
        self.is_animating = True

        # Suspend Python cyclic GC and acquire 1ms Win32 timer strictly during active piece slide
        if not getattr(self, '_gc_disabled_for_anim', False):
            gc.disable()
            self._gc_disabled_for_anim = True
        if not getattr(self, '_winmm_timer_active', False):
            _set_winmm_timer_period(True)
            self._winmm_timer_active = True

        self._invalidate_snapshot(preserve_buffer=True)
        self._board_snapshot = self._build_board_snapshot()
        self._last_anim_dirty_rect = self._get_anim_dirty_rect()
        self._anim_frame_pending = False

        # Reset Debug Timing
        self._anim_start_time = time.perf_counter()
        self._anim_setup_ms = (self._anim_start_time - slide_call_time) * 1000.0
        last_end = getattr(self, '_last_slide_end_time', 0.0)
        if last_end > 0 and (self._anim_start_time - last_end) < 0.250:
            self._inter_move_ms = (self._anim_start_time - last_end) * 1000.0
        else:
            self._inter_move_ms = 0.0
        self._anim_frame_times = []
        
        # Configure and start High-Precision Timer matching monitor refresh rate
        self.precise_anim_timer.stop()
        self.move_anim.stop()
        self.precise_anim_timer.start(self.timer_interval)
        pending_prev_rect = getattr(self, '_pending_prev_anim_dirty_rect', None)
        self._pending_prev_anim_dirty_rect = None
        if (
            not self.debug_anim
            and not getattr(self, '_needs_full_board_paint', True)
            and getattr(self, '_last_painted_flipped', None) == self.flipped
        ):
            start_rect = QRect(self._last_anim_dirty_rect) if self._last_anim_dirty_rect else QRect()
            if pending_prev_rect is not None and not pending_prev_rect.isEmpty():
                start_rect = start_rect.united(pending_prev_rect)
            for sq in (from_square, king_to_sq):
                start_rect = start_rect.united(self._square_widget_rect(sq))
            if rook_data:
                start_rect = start_rect.united(self._square_widget_rect(rook_data['rook_from_square']))
                start_rect = start_rect.united(self._square_widget_rect(rook_data['rook_to_square']))
            if prev_last_move:
                start_rect = start_rect.united(self._square_widget_rect(prev_last_move.from_square))
                start_rect = start_rect.united(self._square_widget_rect(prev_last_move.to_square))
            if not start_rect.isEmpty():
                self.update(start_rect)
            else:
                self.update()
        else:
            self.update() 

    def _begin_drag_perf_mode(self):
        """Suspends cyclic GC and enables 1ms Windows timer resolution during active piece dragging."""
        if not getattr(self, '_gc_disabled_for_drag', False) and gc.isenabled():
            gc.disable()
            self._gc_disabled_for_drag = True
        if not getattr(self, '_winmm_timer_active_for_drag', False):
            _set_winmm_timer_period(True)
            self._winmm_timer_active_for_drag = True

    def _end_drag_perf_mode(self):
        """Stops drag repaint timer and restores GC / timer resolution after dragging ends."""
        if hasattr(self, '_drag_repaint_timer') and self._drag_repaint_timer.isActive():
            self._drag_repaint_timer.stop()
        self._drag_frame_pending = False
        self._drag_dirty = False
        self._last_painted_drag_rect = None
        if getattr(self, '_gc_disabled_for_drag', False):
            self._gc_disabled_for_drag = False
            if not getattr(self, '_gc_disabled_for_anim', False):
                gc.enable()
        if getattr(self, '_winmm_timer_active_for_drag', False):
            _set_winmm_timer_period(False)
            self._winmm_timer_active_for_drag = False

    def _flush_drag_update(self):
        """Issues a synchronous rate-limited dirty-rect repaint during dragging so WM_MOUSEMOVE cannot starve WM_PAINT."""
        if not self.dragging_piece or not self._drag_dirty or self._drag_frame_pending:
            return
        cur_rect = self._get_drag_dirty_rect()
        prev_rect = self._last_painted_drag_rect or self._last_drag_dirty_rect
        upd_rect = cur_rect.united(prev_rect) if (prev_rect is not None and not prev_rect.isEmpty()) else cur_rect
        self._last_drag_dirty_rect = cur_rect
        self._drag_dirty = False
        self._drag_frame_pending = True
        self._drag_last_flush_t = time.perf_counter()
        self.repaint(upd_rect)

    def hideEvent(self, event):
        self._end_drag_perf_mode()
        self.abort_piece_slide()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._end_drag_perf_mode()
        self.abort_piece_slide()
        super().closeEvent(event)

    def abort_piece_slide(self):
        """Immediately stops any ongoing animation and clears animation data."""
        if self.is_animating:
            self.precise_anim_timer.stop()
            self.move_anim.stop()
            self.is_animating = False
            self.animating_piece_data = None
            self._pending_prev_anim_dirty_rect = None
            self._anim_frame_pending = False
            self._invalidate_snapshot()
            if getattr(self, '_gc_disabled_for_anim', False):
                gc.enable()
                self._gc_disabled_for_anim = False
            if getattr(self, '_winmm_timer_active', False):
                _set_winmm_timer_period(False)
                self._winmm_timer_active = False
            self.update()

    def _on_animation_frame(self, value=None):
        if self.animating_piece_data:
            if value is not None:
                self.animating_piece_data['progress'] = value
                if 'rook_piece' in self.animating_piece_data:
                    rook_raw = 0.0 if value <= 0.25 else min(1.0, (float(value) - 0.25) / 0.75)
                    self.animating_piece_data['rook_progress'] = math.sin(rook_raw * (math.pi / 2.0))
            self._anim_frame_times.append(time.perf_counter())
            self.update()

    def _on_precise_anim_tick(self):
        if not self.animating_piece_data or not self.is_animating:
            self.precise_anim_timer.stop()
            return
        
        now = time.perf_counter()
        elapsed_ms = (now - self._anim_start_time) * 1000.0
        raw_progress = min(1.0, elapsed_ms / self.anim_duration) if self.anim_duration > 0 else 1.0
        
        # OutSine Easing Curve: f(t) = sin(t * pi / 2)
        eased_progress = math.sin(raw_progress * (math.pi / 2.0))
        
        self.animating_piece_data['progress'] = eased_progress
        if 'rook_piece' in self.animating_piece_data:
            if raw_progress <= 0.25:
                rook_eased = 0.0
            else:
                rook_raw = min(1.0, (raw_progress - 0.25) / 0.75)
                rook_eased = math.sin(rook_raw * (math.pi / 2.0))
            self.animating_piece_data['rook_progress'] = rook_eased

        if raw_progress >= 1.0:
            self.precise_anim_timer.stop()
            self._anim_frame_pending = False
            self._on_animation_finished()
            return

        if getattr(self, '_anim_frame_pending', False):
            return
        self._anim_frame_pending = True

        if self.debug_anim:
            self.update()
        else:
            cur_rect = self._get_anim_dirty_rect()
            prev_rect = self._last_anim_dirty_rect
            upd_rect = cur_rect.united(prev_rect) if (prev_rect is not None and not prev_rect.isEmpty()) else cur_rect
            self._last_anim_dirty_rect = cur_rect
            if not upd_rect.isEmpty():
                self.update(upd_rect)
            else:
                self.update()

    def _on_animation_finished(self):
        if not self.animating_piece_data: return
        end_time = time.perf_counter()
        self._last_slide_end_time = end_time
        duration_ms = (end_time - self._anim_start_time) * 1000.0
        frame_count = len(self._anim_frame_times)
        avg_fps = (frame_count / (duration_ms / 1000.0)) if duration_ms > 0 else 0.0

        # Compute maximum frame-to-frame gap to catch micro-stutters even when average FPS looks okay
        max_gap_ms = 0.0
        if self._anim_frame_times:
            first_gap = (self._anim_frame_times[0] - self._anim_start_time) * 1000.0
            if first_gap > max_gap_ms:
                max_gap_ms = first_gap
            for i in range(1, len(self._anim_frame_times)):
                gap = (self._anim_frame_times[i] - self._anim_frame_times[i - 1]) * 1000.0
                if gap > max_gap_ms:
                    max_gap_ms = gap
        setup_ms = getattr(self, '_anim_setup_ms', 0.0)
        inter_move_ms = getattr(self, '_inter_move_ms', 0.0)
        
        self._last_anim_stats = {
            "fps": round(avg_fps, 1),
            "frames": frame_count,
            "ms": round(duration_ms, 1),
            "max_gap_ms": round(max_gap_ms, 1),
            "setup_ms": round(setup_ms, 1),
            "inter_move_ms": round(inter_move_ms, 1),
        }
        if self.debug_anim:
            print(
                f"[ANIM DEBUG] Move completed in {duration_ms:.1f}ms | Frames: {frame_count} "
                f"| FPS: {avg_fps:.1f} | MaxGap: {max_gap_ms:.1f}ms | Setup: {setup_ms:.1f}ms"
            )

        # Warn if FPS drops below 75% of target display refresh rate (without artificial 70 FPS cap)
        # or if a severe single-frame hitch / inter-move freeze occurred
        fps_threshold = self.target_fps * 0.75
        gap_threshold_ms = max(45.0, (1000.0 / max(30, self.target_fps)) * 2.5)
        low_fps = (avg_fps < fps_threshold and duration_ms >= 35)
        frame_stutter = (max_gap_ms > gap_threshold_ms and duration_ms >= 35)
        inter_move_stall = (inter_move_ms > 35.0)
        if low_fps or frame_stutter or inter_move_stall:
            logger.warning(
                f"[ANIM PERF] Low animation FPS detected: {avg_fps:.1f} FPS "
                f"(Target: {self.target_fps}Hz, Frames: {frame_count}, Duration: {duration_ms:.1f}ms, "
                f"MaxGap: {max_gap_ms:.1f}ms, Setup: {setup_ms:.1f}ms, InterMove: {inter_move_ms:.1f}ms)"
            )

        d = self.animating_piece_data
        move = d['move']
        is_cap = self.board.is_capture(move)
        is_ep = self.board.is_en_passant(move)

        # Preserve last painted rect + special-move squares so a chained slide erases any mid-flight pixels
        prev_dirty = QRect(self._last_anim_dirty_rect) if (self._last_anim_dirty_rect and not self._last_anim_dirty_rect.isEmpty()) else QRect()
        if 'rook_from_square' in d:
            prev_dirty = prev_dirty.united(self._square_widget_rect(d['rook_from_square']))
            prev_dirty = prev_dirty.united(self._square_widget_rect(d['rook_to_square']))
        if is_ep:
            ep_cap_sq = chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
            prev_dirty = prev_dirty.united(self._square_widget_rect(ep_cap_sq))
        self._pending_prev_anim_dirty_rect = prev_dirty if not prev_dirty.isEmpty() else None

        self.is_animating = False
        self._anim_frame_pending = False
        self.board.push(move)
        self.last_move = move
        self.last_move_was_capture = is_cap
        self.animating_piece_data = None
        self._invalidate_snapshot(preserve_buffer=True)
        self.clear_user_drawings()
        self.piece_slide_finished.emit()

        # Restore Python cyclic GC only once the entire animation sequence is done
        if not self.is_animating:
            self._pending_prev_anim_dirty_rect = None
            if getattr(self, '_gc_disabled_for_anim', False):
                gc.enable()
                self._gc_disabled_for_anim = False
            if getattr(self, '_winmm_timer_active', False):
                _set_winmm_timer_period(False)
                self._winmm_timer_active = False
            self.update()

    def draw_piece(self, painter, piece, col, row, size, scale_factor=1.0):
        key = PIECE_KEY_MAP.get((piece.piece_type, piece.color))
        if key and key in self.piece_pixmaps:
            pm = self.piece_pixmaps[key]
            if scale_factor == 1.0 and not getattr(self, '_is_resizing', False):
                painter.drawPixmap(QPointF(col * size, row * size), pm)
            else:
                # Center-aligned scaling (also used for smooth live-resize before SVG re-rasterization)
                offset = (size * (scale_factor - 1.0)) / 2.0
                target_rect = QRectF(col * size - offset, row * size - offset, size * scale_factor, size * scale_factor)
                painter.drawPixmap(target_rect, pm, QRectF(pm.rect()))
