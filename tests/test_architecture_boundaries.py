import ast
import json
import os


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(BASE_DIR, "opening_fenix")
CORE_DIR = os.path.join(PKG_DIR, "core")


def test_core_has_no_qtwidgets_gui_or_creator_imports():
    """Enforces clean architecture: opening_fenix/core/ must not import PyQt6.QtWidgets, gui, or creator."""
    violations = []
    for dp, _, fns in os.walk(CORE_DIR):
        if "__pycache__" in dp:
            continue
        for fn in sorted(fns):
            if not fn.endswith(".py"):
                continue
            path = os.path.join(dp, fn)
            rel = os.path.relpath(path, BASE_DIR)
            with open(path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith(("PyQt6.QtWidgets", "opening_fenix.gui", "opening_fenix.creator")):
                            violations.append(f"{rel}:{node.lineno} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod.startswith(("PyQt6.QtWidgets", "opening_fenix.gui", "opening_fenix.creator")):
                        violations.append(f"{rel}:{node.lineno} imports from {mod}")
    assert not violations, "Forbidden core/ imports found:\n" + "\n".join(violations)


def test_dead_and_scratch_files_removed():
    """Ensures dead/scratch files are not shipped inside opening_fenix/."""
    forbidden = [
        os.path.join(PKG_DIR, "creator", "new.py"),
        os.path.join(PKG_DIR, "gui", "scratch"),
        os.path.join(PKG_DIR, "gui", "controllers", "app_controller.py"),
        os.path.join(PKG_DIR, "core", "repositories"),
    ]
    for p in forbidden:
        assert not os.path.exists(p), f"Dead/scratch path should not exist: {p}"


def test_backwards_compatibility_reexports_importable():
    """Verifies legacy import paths and re-exports remain intact for existing callers/tests."""
    from opening_fenix.core.utils import (
        get_user_dir,
        get_ssl_context,
        safe_urlopen,
        normalize_fen,
        parse_comment,
        get_repertoire_db_path,
        get_repertoire_cover_path,
    )
    from opening_fenix.core.services.update_service import get_config_dict, save_config_dict
    from opening_fenix.creator.repo_selection_dialog import get_repertoire_cover_path as dlg_cover
    from opening_fenix.creator.creator_window import (
        CreatorWindow,
        CreatorBackend,
        LocalizedExporter,
        EngineThread,
        ActiveRepoButton,
    )
    from opening_fenix.gui.dialogs.unified_settings_dialog import (
        UnifiedSettingsDialog,
        ToggleSwitch,
        DeleteLevelDialog,
        AddLevelDialog,
        DiagnosticDialog,
        _detached_threads_keepalive,
    )

    assert callable(get_user_dir)
    assert callable(get_ssl_context)
    assert callable(safe_urlopen)
    assert callable(normalize_fen)
    assert callable(parse_comment)
    assert callable(get_repertoire_db_path)
    assert get_repertoire_cover_path is dlg_cover
    assert callable(get_config_dict) and callable(save_config_dict)
    assert CreatorWindow and CreatorBackend and LocalizedExporter and EngineThread and ActiveRepoButton
    assert UnifiedSettingsDialog and ToggleSwitch and DeleteLevelDialog and AddLevelDialog and DiagnosticDialog
    assert isinstance(_detached_threads_keepalive, list)


def test_config_service_preserves_older_version_keys(tmp_path):
    """Verifies ConfigService preserves all legacy/unknown keys in older-version config.json files."""
    from opening_fenix.core import config_service

    legacy_cfg = {
        "engine_path": "C:\\Engines\\stockfish.exe",
        "ui_language": "de",
        "auto_login_profile": "Felix",
        "legacy_custom_flag_v1": True,
        "unknown_nested_setting": {"alpha": 1, "beta": "keep"},
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(legacy_cfg, indent=4), encoding="utf-8")

    updated = config_service.update_config({"master_volume": 75}, user_dir=str(tmp_path))
    assert updated["master_volume"] == 75
    assert updated["legacy_custom_flag_v1"] is True
    assert updated["unknown_nested_setting"] == {"alpha": 1, "beta": "keep"}
    assert updated["auto_login_profile"] == "Felix"

    reloaded = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert reloaded == updated


def test_monolith_size_regression_guard():
    """Prevents creator_window.py and unified_settings_dialog.py from regrowing into monoliths."""
    with open(os.path.join(PKG_DIR, "creator", "creator_window.py"), encoding="utf-8") as f:
        cw_lines = len(f.read().splitlines())
    with open(os.path.join(PKG_DIR, "gui", "dialogs", "unified_settings_dialog.py"), encoding="utf-8") as f:
        usd_lines = len(f.read().splitlines())
    assert cw_lines < 2500, f"creator_window.py grew too large: {cw_lines} lines"
    assert usd_lines < 2000, f"unified_settings_dialog.py grew too large: {usd_lines} lines"
