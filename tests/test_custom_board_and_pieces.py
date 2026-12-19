import os
import zipfile

import pytest
from PyQt6.QtGui import QColor, QImage

from opening_fenix.gui.piece_set_manager import (
    BUILTIN_PIECE_SETS,
    CANONICAL_PIECE_KEYS,
    DEFAULT_PIECE_SET,
    delete_custom_piece_set,
    import_custom_piece_set,
    list_available_piece_sets,
    load_piece_set_assets,
)
from opening_fenix.gui.widgets.board_previews import LiveBoardPreviewWidget
from opening_fenix.gui.widgets.board_widget import (
    CUSTOM_HIGHLIGHT_KEY,
    CUSTOM_THEME_KEY,
    ChessBoardWidget,
    THEMES,
)
from opening_fenix.gui.widgets.variation_tree_popover import MiniChessBoardWidget

_VALID_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>'


def _make_png_bytes() -> bytes:
    from PyQt6.QtCore import QBuffer, QIODevice

    img = QImage(32, 32, QImage.Format.Format_ARGB32)
    img.fill(QColor("#336699"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


@pytest.mark.parametrize("set_id", list(BUILTIN_PIECE_SETS.keys()))
def test_builtin_piece_sets_load_and_bake_pixmaps(qapp, set_id):
    assets = load_piece_set_assets(set_id)
    assert set(assets.keys()) == set(CANONICAL_PIECE_KEYS)
    for k, asset in assets.items():
        assert asset.isValid(), f"{set_id}/{k} should be valid"

    board = ChessBoardWidget()
    board.resize(400, 400)
    board.set_piece_set(set_id, piece_scale=90)
    assert board.piece_set == set_id
    assert board.piece_scale == 90
    assert set(board.piece_pixmaps.keys()) == set(CANONICAL_PIECE_KEYS)
    for pm in board.piece_pixmaps.values():
        assert not pm.isNull()


def test_import_custom_piece_set_from_folder_and_fallback_and_delete(qapp, mock_user_dir, tmp_path):
    src_dir = tmp_path / "My Custom Folder"
    src_dir.mkdir()
    png_bytes = _make_png_bytes()

    # Mix canonical names and tokenized names + SVG & PNG
    name_map = {
        "wP": "white_pawn.svg",
        "wN": "w_knight.png",
        "wB": "wB.svg",
        "wR": "white-rook.png",
        "wQ": "wQ.svg",
        "wK": "white_king.svg",
        "bP": "black_pawn.png",
        "bN": "bn.svg",
        "bB": "bB.svg",
        "bR": "black-rook.svg",
        "bQ": "bQ.png",
        "bK": "bk.svg",
    }
    for _key, fname in name_map.items():
        data = _VALID_SVG if fname.endswith(".svg") else png_bytes
        (src_dir / fname).write_bytes(data)

    ok, msg, set_id = import_custom_piece_set(str(src_dir), set_name="MyCoolSet")
    assert ok is True, msg
    assert set_id == "custom:MyCoolSet"

    available_ids = [item["id"] for item in list_available_piece_sets()]
    assert "custom:MyCoolSet" in available_ids

    board = ChessBoardWidget()
    board.resize(360, 360)
    board.set_piece_set(set_id, piece_scale=85)
    assert board.piece_set == "custom:MyCoolSet"
    assert board.piece_scale == 85
    assert set(board.piece_pixmaps.keys()) == set(CANONICAL_PIECE_KEYS)

    # Test per-piece fallback if one file is removed from the custom set
    os.remove(os.path.join(mock_user_dir, "piece_sets", "MyCoolSet", "wK.svg"))
    from opening_fenix.gui.piece_set_manager import invalidate_piece_set_cache

    invalidate_piece_set_cache(set_id)
    assets_after = load_piece_set_assets(set_id)
    assert set(assets_after.keys()) == set(CANONICAL_PIECE_KEYS)
    assert assets_after["wK"].isValid()

    # Delete custom set
    del_ok, _ = delete_custom_piece_set(set_id)
    assert del_ok is True
    assert set_id not in [item["id"] for item in list_available_piece_sets()]


def test_import_custom_piece_set_from_zip_and_reject_incomplete_or_traversal(mock_user_dir, tmp_path):
    zip_path = tmp_path / "good_set.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for k in CANONICAL_PIECE_KEYS:
            zf.writestr(f"nested/{k}.svg", _VALID_SVG)
        # Traversal entry must be ignored safely
        zf.writestr("../evil.svg", _VALID_SVG)

    ok, msg, set_id = import_custom_piece_set(str(zip_path), set_name="ZipPieces")
    assert ok is True, msg
    assert set_id == "custom:ZipPieces"
    assert not os.path.exists(os.path.join(mock_user_dir, "evil.svg"))

    bad_zip = tmp_path / "incomplete.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("wK.svg", _VALID_SVG)

    bad_ok, bad_msg, bad_id = import_custom_piece_set(str(bad_zip), set_name="BrokenSet")
    assert bad_ok is False
    assert bad_id is None
    assert "bK" in bad_msg


def test_custom_board_colors_presets_and_highlight_opacity(qapp):
    board = ChessBoardWidget()
    board.set_theme(CUSTOM_THEME_KEY, custom_light="#112233", custom_dark="#445566")
    assert board.light_color.name().lower() == "#112233"
    assert board.dark_color.name().lower() == "#445566"

    presets = {"Ocean": {"light": "#DDEEFF", "dark": "#224466"}}
    board.set_theme("user:Ocean", custom_themes=presets)
    assert board.light_color.name().lower() == "#ddeeff"
    assert board.dark_color.name().lower() == "#224466"

    # Unknown user preset falls back cleanly to Braun (Klassisch)
    board.set_theme("user:Missing", custom_themes=presets)
    assert board.light_color == THEMES["Braun (Klassisch)"][0]

    board.set_highlight_color(CUSTOM_HIGHLIGHT_KEY, custom_hex="#FF00AA", custom_opacity_pct=60)
    assert board.highlight_color.red() == 255
    assert board.highlight_color.green() == 0
    assert board.highlight_color.blue() == 170
    assert board.highlight_color.alpha() == int(round(255 * 0.60))

    # Preview & MiniBoard reflect custom colors and piece set
    preview = LiveBoardPreviewWidget(
        theme_key="user:Ocean",
        hl_key=CUSTOM_HIGHLIGHT_KEY,
        custom_themes=presets,
        custom_hl_hex="#FF00AA",
        custom_hl_opacity=60,
        piece_set="cburnett",
        piece_scale=85,
    )
    lc, dc = preview._resolve_theme_colors()
    assert lc.name().lower() == "#ddeeff"
    assert dc.name().lower() == "#224466"
    assert preview.piece_set == "cburnett"
    assert preview.piece_scale == 85

    mini = MiniChessBoardWidget()
    mini.set_theme("user:Ocean", custom_themes=presets, piece_set=DEFAULT_PIECE_SET, piece_scale=90)
    assert mini._light_color.name().lower() == "#ddeeff"
    assert mini._dark_color.name().lower() == "#224466"
    assert mini._piece_scale == 90
