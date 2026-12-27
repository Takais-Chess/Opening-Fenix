import os
import re
import shutil
import zipfile
from collections import OrderedDict
from typing import Dict, List, Optional, Tuple

from PyQt6 import sip
from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QIcon, QImage, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from opening_fenix.core.data_tools import get_base_path, get_user_dir
from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui

CANONICAL_PIECE_KEYS: Tuple[str, ...] = (
    "wP", "wN", "wB", "wR", "wQ", "wK",
    "bP", "bN", "bB", "bR", "bQ", "bK",
)

DEFAULT_PIECE_SET = "merida"

BUILTIN_PIECE_SETS: "OrderedDict[str, str]" = OrderedDict([
    ("merida", "Merida (Standard)"),
    ("cburnett", "Cburnett (Klassisch)"),
    ("chessnut", "Chessnut (Modern)"),
    ("fantasy", "Fantasy"),
    ("spatial", "Spatial (3D)"),
    ("mpchess", "MPChess (Minimal)"),
])

SUPPORTED_PIECE_EXTS: Tuple[str, ...] = (".svg", ".png", ".webp")
_EXT_PRIORITY = {ext: idx for idx, ext in enumerate(SUPPORTED_PIECE_EXTS)}

_COLOR_TOKENS = {
    "w": "w", "white": "w", "light": "w", "weiss": "w",
    "b": "b", "black": "b", "dark": "b", "schwarz": "b",
}

_PIECE_TOKENS = {
    "p": "P", "pawn": "P", "bauer": "P",
    "n": "N", "knight": "N", "springer": "N",
    "b": "B", "bishop": "B", "laeufer": "B",
    "r": "R", "rook": "R", "turm": "R",
    "q": "Q", "queen": "Q", "dame": "Q",
    "k": "K", "king": "K", "koenig": "K",
}

_DIRECT_STEM_MAP = {k.lower(): k for k in CANONICAL_PIECE_KEYS}

# Cache: (set_id, dir_mtime_ns) -> dict[str, PieceAsset]
_PIECE_ASSET_CACHE: Dict[Tuple[str, int], Dict[str, "PieceAsset"]] = {}


class PieceAsset:
    """Unified renderer for either a vector SVG or a raster PNG/WebP chess piece."""

    def __init__(
        self,
        svg_renderer: Optional[QSvgRenderer] = None,
        image: Optional[QImage] = None,
    ) -> None:
        self.svg_renderer = svg_renderer
        self.image = image

    def isValid(self) -> bool:
        if self.svg_renderer is not None:
            return (not sip.isdeleted(self.svg_renderer)) and self.svg_renderer.isValid()
        if self.image is not None:
            return not self.image.isNull()
        return False

    def render(self, painter: QPainter, target_rect: QRectF) -> None:
        if self.svg_renderer is not None:
            if not sip.isdeleted(self.svg_renderer) and self.svg_renderer.isValid():
                self.svg_renderer.render(painter, target_rect)
            return
        if self.image is None or self.image.isNull():
            return
        tw = max(1.0, target_rect.width())
        th = max(1.0, target_rect.height())
        iw = max(1, self.image.width())
        ih = max(1, self.image.height())
        scale_f = min(tw / float(iw), th / float(ih))
        draw_w = max(1.0, iw * scale_f)
        draw_h = max(1.0, ih * scale_f)
        dx = target_rect.x() + (tw - draw_w) / 2.0
        dy = target_rect.y() + (th - draw_h) / 2.0
        fitted = QRectF(dx, dy, draw_w, draw_h)

        # Use area-averaged SmoothTransformation when downscaling large raster images
        dpr = painter.device().devicePixelRatioF() if painter.device() else 1.0
        phys_w = max(1, int(round(draw_w * dpr)))
        phys_h = max(1, int(round(draw_h * dpr)))
        if iw > phys_w * 1.5 or ih > phys_h * 1.5:
            scaled_img = self.image.scaled(
                phys_w,
                phys_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawImage(fitted, scaled_img)
        else:
            painter.drawImage(fitted, self.image)


def clamp_piece_scale(scale_pct) -> int:
    try:
        val = int(round(float(scale_pct)))
    except (TypeError, ValueError):
        return 100
    return max(75, min(100, val))


def get_user_piece_sets_root() -> str:
    return os.path.join(get_user_dir(), "piece_sets")


def is_custom_piece_set(set_id: Optional[str]) -> bool:
    return isinstance(set_id, str) and set_id.startswith("custom:")


def _is_safe_folder_name(name: str) -> bool:
    if not isinstance(name, str) or not name.strip():
        return False
    if "\x00" in name or "/" in name or "\\" in name or name.strip() in (".", ".."):
        return False
    return True


def _sanitize_set_name(raw_name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (raw_name or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned or "Custom Pieces"


def resolve_piece_set_dir(set_id: Optional[str]) -> str:
    default_dir = os.path.join(get_base_path(), "assets", "pieces")
    if not set_id or not isinstance(set_id, str) or set_id == DEFAULT_PIECE_SET:
        return default_dir
    if set_id in BUILTIN_PIECE_SETS:
        candidate = os.path.join(default_dir, set_id)
        if os.path.isdir(candidate):
            return candidate
        return default_dir
    if is_custom_piece_set(set_id):
        folder_name = set_id[len("custom:"):]
        if _is_safe_folder_name(folder_name):
            candidate = os.path.join(get_user_piece_sets_root(), folder_name)
            if os.path.isdir(candidate):
                return candidate
    return default_dir


def list_available_piece_sets() -> List[Dict[str, object]]:
    """Returns built-in piece sets followed by any user-imported custom piece sets."""
    items: List[Dict[str, object]] = []
    for set_id, label in BUILTIN_PIECE_SETS.items():
        items.append({
            "id": set_id,
            "label_key": f"piece_sets.{set_id}",
            "fallback_label": label,
            "is_custom": False,
        })

    custom_root = get_user_piece_sets_root()
    if os.path.isdir(custom_root):
        try:
            entries = sorted(os.listdir(custom_root), key=lambda s: s.lower())
        except OSError:
            entries = []
        for entry in entries:
            if not _is_safe_folder_name(entry):
                continue
            full_dir = os.path.join(custom_root, entry)
            if not os.path.isdir(full_dir):
                continue
            # Require at least one valid canonical piece file inside
            has_piece = False
            for key in CANONICAL_PIECE_KEYS:
                for ext in SUPPORTED_PIECE_EXTS:
                    if os.path.isfile(os.path.join(full_dir, f"{key}{ext}")):
                        has_piece = True
                        break
                if has_piece:
                    break
            if has_piece:
                items.append({
                    "id": f"custom:{entry}",
                    "label_key": None,
                    "fallback_label": entry,
                    "is_custom": True,
                })
    return items


def _load_single_piece_asset(file_path: str) -> Optional[PieceAsset]:
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".svg":
        renderer = QSvgRenderer(file_path)
        if renderer.isValid():
            return PieceAsset(svg_renderer=renderer)
        return None
    if ext in (".png", ".webp"):
        img = QImage(file_path)
        if not img.isNull():
            return PieceAsset(image=img)
        return None
    return None


def invalidate_piece_set_cache(set_id: Optional[str] = None) -> None:
    if set_id is None:
        _PIECE_ASSET_CACHE.clear()
        return
    for key in [k for k in _PIECE_ASSET_CACHE if k[0] == set_id]:
        _PIECE_ASSET_CACHE.pop(key, None)


def load_piece_set_assets(set_id: Optional[str] = None) -> Dict[str, PieceAsset]:
    """
    Loads all 12 canonical PieceAsset objects for `set_id`, falling back
    per-piece to the default Merida SVG set if any file is missing or invalid.
    """
    eff_id = set_id if (isinstance(set_id, str) and set_id.strip()) else DEFAULT_PIECE_SET
    target_dir = resolve_piece_set_dir(eff_id)
    default_dir = os.path.join(get_base_path(), "assets", "pieces")

    try:
        dir_mtime = os.stat(target_dir).st_mtime_ns
    except OSError:
        dir_mtime = 0

    cache_key = (eff_id, dir_mtime)
    cached = _PIECE_ASSET_CACHE.get(cache_key)
    if cached is not None and all(a.isValid() for a in cached.values()):
        return cached

    assets: Dict[str, PieceAsset] = {}
    for key in CANONICAL_PIECE_KEYS:
        loaded: Optional[PieceAsset] = None
        for ext in SUPPORTED_PIECE_EXTS:
            candidate = os.path.join(target_dir, f"{key}{ext}")
            if os.path.isfile(candidate):
                loaded = _load_single_piece_asset(candidate)
                if loaded is not None:
                    break
        if loaded is None and target_dir != default_dir:
            for ext in SUPPORTED_PIECE_EXTS:
                fallback_path = os.path.join(default_dir, f"{key}{ext}")
                if os.path.isfile(fallback_path):
                    loaded = _load_single_piece_asset(fallback_path)
                    if loaded is not None:
                        break
        if loaded is not None:
            assets[key] = loaded

    if len(_PIECE_ASSET_CACHE) > 24:
        _PIECE_ASSET_CACHE.clear()
    _PIECE_ASSET_CACHE[cache_key] = assets
    return assets


def bake_piece_pixmaps(
    set_id: Optional[str],
    square_size: float,
    dpr: float,
    piece_scale: int = 100,
) -> Dict[str, QPixmap]:
    """Pre-bakes native-DPR QPixmaps for all 12 pieces in the requested set and scale."""
    phys_s = max(1, int(round(square_size * max(1.0, float(dpr)))))
    scale_pct = clamp_piece_scale(piece_scale)
    inset = float(square_size) * (1.0 - scale_pct / 100.0) / 2.0
    target_rect = QRectF(
        inset,
        inset,
        max(1.0, float(square_size) - 2.0 * inset),
        max(1.0, float(square_size) - 2.0 * inset),
    )

    assets = load_piece_set_assets(set_id)
    pixmaps: Dict[str, QPixmap] = {}
    for key, asset in assets.items():
        pm = QPixmap(phys_s, phys_s)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        asset.render(painter, target_rect)
        painter.end()
        pixmaps[key] = pm
    return pixmaps


_PREVIEW_ICON_CACHE: Dict[Tuple[str, int, int, str], QIcon] = {}


def make_piece_set_preview_icon(
    set_id: Optional[str],
    size_px: int = 20,
    piece_key: str = "wN",
) -> QIcon:
    """Renders and caches a crisp 2x DPR preview icon loading ONLY the requested piece file."""
    eff_id = set_id if (isinstance(set_id, str) and set_id.strip()) else DEFAULT_PIECE_SET
    target_dir = resolve_piece_set_dir(eff_id)
    default_dir = os.path.join(get_base_path(), "assets", "pieces")
    try:
        dir_mtime = os.stat(target_dir).st_mtime_ns
    except OSError:
        dir_mtime = 0

    cache_key = (eff_id, dir_mtime, int(size_px), str(piece_key))
    cached_icon = _PREVIEW_ICON_CACHE.get(cache_key)
    if cached_icon is not None and not cached_icon.isNull():
        return cached_icon

    # Reuse already-loaded asset cache if present; otherwise load ONLY the single requested piece
    asset: Optional[PieceAsset] = None
    cached_assets = _PIECE_ASSET_CACHE.get((eff_id, dir_mtime))
    if cached_assets is not None:
        asset = cached_assets.get(piece_key) or next(iter(cached_assets.values()), None)
    if asset is None or not asset.isValid():
        for ext in SUPPORTED_PIECE_EXTS:
            candidate = os.path.join(target_dir, f"{piece_key}{ext}")
            if os.path.isfile(candidate):
                asset = _load_single_piece_asset(candidate)
                if asset is not None:
                    break
        if (asset is None or not asset.isValid()) and target_dir != default_dir:
            for ext in SUPPORTED_PIECE_EXTS:
                fallback_path = os.path.join(default_dir, f"{piece_key}{ext}")
                if os.path.isfile(fallback_path):
                    asset = _load_single_piece_asset(fallback_path)
                    if asset is not None:
                        break
    if asset is None or not asset.isValid():
        return QIcon()

    dpr = 2.0
    phys = max(2, int(round(size_px * dpr)))
    pm = QPixmap(phys, phys)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    pad = max(1.0, size_px * 0.06)
    asset.render(painter, QRectF(pad, pad, size_px - 2 * pad, size_px - 2 * pad))
    painter.end()
    icon = QIcon(pm)
    if len(_PREVIEW_ICON_CACHE) > 64:
        _PREVIEW_ICON_CACHE.clear()
    _PREVIEW_ICON_CACHE[cache_key] = icon
    return icon


def match_canonical_piece_key(filename: str) -> Optional[Tuple[str, str]]:
    """
    Matches a piece filename (e.g. 'wN', 'white_knight', 'b-k')
    to `(canonical_key, lowercase_ext)` or returns None.
    """
    base = os.path.basename(filename)
    stem, ext = os.path.splitext(base)
    ext_low = ext.lower()
    if ext_low not in SUPPORTED_PIECE_EXTS:
        return None

    stem_low = stem.strip().lower()
    if stem_low in _DIRECT_STEM_MAP:
        return _DIRECT_STEM_MAP[stem_low], ext_low

    tokens = [t for t in re.split(r"[\s_\-\.]+", stem_low) if t]
    if len(tokens) < 2:
        return None

    found_color = None
    found_piece = None
    for tok in tokens:
        if found_color is None and tok in _COLOR_TOKENS:
            found_color = _COLOR_TOKENS[tok]
            continue
        if found_piece is None and tok in _PIECE_TOKENS:
            found_piece = _PIECE_TOKENS[tok]

    if found_color and found_piece:
        return f"{found_color}{found_piece}", ext_low
    return None


def _validate_piece_bytes(data: bytes, ext_low: str) -> bool:
    if not data or len(data) > 10 * 1024 * 1024:
        return False
    if ext_low == ".svg":
        renderer = QSvgRenderer(QByteArray(data))
        return renderer.isValid()
    if ext_low in (".png", ".webp"):
        img = QImage.fromData(data)
        return not img.isNull()
    return False


def import_custom_piece_set(
    source_path: str,
    set_name: Optional[str] = None,
) -> Tuple[bool, str, Optional[str]]:
    """
    Imports a custom piece set from a directory or .zip archive into
    `<user_dir>/piece_sets/<safe_name>/`.
    """
    if not source_path or not os.path.exists(source_path):
        return False, tr_ui("settings.piece_import_missing_source", "Quelle nicht gefunden."), None

    candidates: Dict[str, Tuple[int, str, bytes]] = {}  # key -> (prio, ext, raw_bytes)

    try:
        if os.path.isfile(source_path) and source_path.lower().endswith(".zip"):
            raw_default_name = os.path.splitext(os.path.basename(source_path))[0]
            with zipfile.ZipFile(source_path, "r") as zf:
                infos = zf.infolist()
                if len(infos) > 300:
                    return False, tr_ui("settings.piece_import_too_many_files", "Das ZIP-Archiv enthält zu viele Dateien."), None
                for info in infos:
                    if info.is_dir():
                        continue
                    norm_member = info.filename.replace("\\", "/")
                    if norm_member.startswith("/") or ".." in norm_member.split("/"):
                        continue
                    if "__MACOSX" in norm_member.split("/"):
                        continue
                    if info.file_size <= 0 or info.file_size > 10 * 1024 * 1024:
                        continue
                    matched = match_canonical_piece_key(norm_member)
                    if not matched:
                        continue
                    key, ext_low = matched
                    data = zf.read(info)
                    if not _validate_piece_bytes(data, ext_low):
                        continue
                    prio = _EXT_PRIORITY.get(ext_low, 99)
                    if key not in candidates or prio < candidates[key][0]:
                        candidates[key] = (prio, ext_low, data)
        elif os.path.isdir(source_path):
            raw_default_name = os.path.basename(os.path.abspath(source_path))

            def _scan_dir(dir_path: str) -> None:
                for entry in os.listdir(dir_path):
                    full = os.path.join(dir_path, entry)
                    if not os.path.isfile(full):
                        continue
                    matched = match_canonical_piece_key(entry)
                    if not matched:
                        continue
                    key, ext_low = matched
                    try:
                        with open(full, "rb") as f:
                            data = f.read()
                    except OSError:
                        continue
                    if not _validate_piece_bytes(data, ext_low):
                        continue
                    prio = _EXT_PRIORITY.get(ext_low, 99)
                    if key not in candidates or prio < candidates[key][0]:
                        candidates[key] = (prio, ext_low, data)

            _scan_dir(source_path)
            if len(candidates) < len(CANONICAL_PIECE_KEYS):
                subdirs = [
                    os.path.join(source_path, d)
                    for d in os.listdir(source_path)
                    if os.path.isdir(os.path.join(source_path, d)) and d != "__MACOSX"
                ]
                for sub in subdirs[:5]:
                    _scan_dir(sub)
        else:
            return False, tr_ui("settings.piece_import_unsupported_source", "Bitte wähle einen Ordner oder eine ZIP-Datei aus."), None
    except zipfile.BadZipFile:
        return False, tr_ui("settings.piece_import_bad_zip", "Die ausgewählte ZIP-Datei ist beschädigt."), None
    except Exception as e:
        logger.error(f"Error importing custom piece set: {e}")
        return False, str(e), None

    missing = [k for k in CANONICAL_PIECE_KEYS if k not in candidates]
    if missing:
        missing_str = ", ".join(missing)
        return (
            False,
            tr_ui(
                "settings.piece_import_incomplete",
                "Folgende Figuren fehlen oder sind ungültig: {missing}",
                missing=missing_str,
            ),
            None,
        )

    safe_name = _sanitize_set_name(set_name if set_name is not None else raw_default_name)
    root_dir = get_user_piece_sets_root()
    os.makedirs(root_dir, exist_ok=True)
    dest_dir = os.path.join(root_dir, safe_name)

    if os.path.exists(dest_dir):
        shutil.rmtree(dest_dir, ignore_errors=True)
    os.makedirs(dest_dir, exist_ok=True)

    for key, (_prio, ext_low, data) in candidates.items():
        with open(os.path.join(dest_dir, f"{key}{ext_low}"), "wb") as f:
            f.write(data)

    set_id = f"custom:{safe_name}"
    invalidate_piece_set_cache(set_id)
    return True, tr_ui("settings.piece_import_success", "Figurensatz '{name}' importiert.", name=safe_name), set_id


def delete_custom_piece_set(set_id: str) -> Tuple[bool, str]:
    if not is_custom_piece_set(set_id):
        return False, tr_ui("settings.piece_delete_builtin_err", "Standard-Figurensätze können nicht gelöscht werden.")
    folder_name = set_id[len("custom:"):]
    if not _is_safe_folder_name(folder_name):
        return False, "Invalid piece set name."
    target_dir = os.path.join(get_user_piece_sets_root(), folder_name)
    if os.path.isdir(target_dir):
        shutil.rmtree(target_dir, ignore_errors=True)
    invalidate_piece_set_cache(set_id)
    return True, tr_ui("settings.piece_delete_success", "Figurensatz '{name}' gelöscht.", name=folder_name)
