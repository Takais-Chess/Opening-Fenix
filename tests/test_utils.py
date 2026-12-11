import pytest
import os
import json
import chess
from opening_fenix.core.utils import (
    get_base_path,
    get_user_dir,
    _update_lichess_delay_config,
    normalize_fen,
    get_repertoire_dir,
    get_repertoire_db_path,
    initialize_repertoire_assets,
    migrate_repertoire_storage,
    localize_san,
    natural_sort_key
)

def test_natural_sort_key():
    items = [
        "11) Archangel with 7.Nxe5",
        "1) Archangel with 5.Qe2",
        "2) Archangel with 6.c3",
        "10) Archangel with 6.d3",
        "100) Deep line",
        "Quickstarter Guide",
        "20) Another variation",
    ]
    sorted_items = sorted(items, key=natural_sort_key)
    expected = [
        "1) Archangel with 5.Qe2",
        "2) Archangel with 6.c3",
        "10) Archangel with 6.d3",
        "11) Archangel with 7.Nxe5",
        "20) Another variation",
        "100) Deep line",
        "Quickstarter Guide",
    ]
    assert sorted_items == expected
    # Test None and empty string
    assert natural_sort_key(None) == []
    assert natural_sort_key("") == []

def test_get_paths():
    # Basic sanity checks
    assert get_base_path() is not None
    assert get_user_dir() is not None

def test_update_lichess_delay_config(mock_user_dir):
    config_path = os.path.join(mock_user_dir, "config.json")
    
    # Update delay
    _update_lichess_delay_config(0.5)
    
    # Verify file content
    with open(config_path, "r") as f:
        config = json.load(f)
    assert config["lichess_delay"] == 0.5
    
    # Update again
    _update_lichess_delay_config(1.0)
    with open(config_path, "r") as f:
        config = json.load(f)
    assert config["lichess_delay"] == 1.0

def test_normalize_fen():
    board = chess.Board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
    assert normalize_fen(board) == "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"

def test_get_repertoire_dir(mock_user_dir):
    repo_base = os.path.join(mock_user_dir, "repertoires")
    
    # Test True
    assert get_repertoire_dir("Repo", is_test=True) == os.path.join(repo_base, "test", "Repo")
    # Test False
    assert get_repertoire_dir("Repo", is_test=False) == os.path.join(repo_base, "Repo")
    
    # Test None (Fallback by discovery)
    regular_path = os.path.join(repo_base, "Exist")
    os.makedirs(regular_path)
    assert get_repertoire_dir("Exist") == regular_path
    
    test_path = os.path.join(repo_base, "test", "ExistTest")
    os.makedirs(test_path)
    assert get_repertoire_dir("ExistTest") == test_path
    
    # Test None (Fallback by name)
    assert get_repertoire_dir("TestNew") == os.path.join(repo_base, "test", "TestNew")
    assert get_repertoire_dir("New") == os.path.join(repo_base, "New")

def test_get_repertoire_db_path(mock_user_dir):
    path = get_repertoire_db_path("MyRepo", is_test=False)
    assert path.endswith("MyRepo\\MyRepo.db") or path.endswith("MyRepo/MyRepo.db")

def test_initialize_repertoire_assets(temp_dir):
    initialize_repertoire_assets(temp_dir)
    assert os.path.exists(os.path.join(temp_dir, "Model Games.pgn"))
    assert os.path.exists(os.path.join(temp_dir, "Typical Motives.pgn"))
    assert os.path.isdir(os.path.join(temp_dir, "Tactics"))
    assert os.path.exists(os.path.join(temp_dir, "Tactics", "Tactics.pgn"))

def test_migrate_repertoire_storage(mock_user_dir):
    repo_base = os.path.join(mock_user_dir, "repertoires")
    os.makedirs(repo_base, exist_ok=True)
    
    # Create legacy DB
    old_db = os.path.join(repo_base, "Legacy.db")
    with open(old_db, "w") as f: f.write("db")
    
    # Create legacy test DB
    old_test_db = os.path.join(repo_base, "TestLegacy.db")
    with open(old_test_db, "w") as f: f.write("test_db")
    
    migrate_repertoire_storage()
    
    # Verify migration
    assert not os.path.exists(old_db)
    assert os.path.exists(os.path.join(repo_base, "Legacy", "Legacy.db"))
    assert os.path.exists(os.path.join(repo_base, "test", "TestLegacy", "TestLegacy.db"))

def test_localize_san():
    assert localize_san("e4", "en") == "e4"
    assert localize_san("e4", "de") == "e4"
    assert localize_san("Nf3", "de") == "Sf3"
    assert localize_san("Bxe4", "de") == "Lxe4"
    assert localize_san("Qd4", "de") == "Dd4"
    assert localize_san("Rad1", "de") == "Tad1"
    assert localize_san("e8=Q", "de") == "e8=D"
    assert localize_san("Kf2", "de") == "Kf2" # King stays K
    assert localize_san("Nf3", "unknown") == "Nf3"


def test_get_ssl_context_and_safe_urlopen():
    from opening_fenix.core.utils import get_ssl_context, safe_urlopen
    import urllib.request
    import urllib.error
    from unittest.mock import MagicMock, patch

    ctx_verified = get_ssl_context(verify=True)
    assert ctx_verified is not None

    ctx_unverified = get_ssl_context(verify=False)
    assert ctx_unverified is not None

    req = urllib.request.Request("https://example.com")

    # 1. Normal success
    mock_resp = MagicMock()
    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
        resp = safe_urlopen(req)
        assert resp == mock_resp
        assert mock_open.call_count == 1

    # 2. SSL error raises by default (no silent MITM downgrade)
    ssl_err = urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    call_count = 0
    def side_effect(r, context=None, timeout=None):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise ssl_err
        return mock_resp

    import pytest
    with patch("urllib.request.urlopen", side_effect=side_effect):
        with pytest.raises(urllib.error.URLError):
            safe_urlopen(req)
        assert call_count == 1

    # 3. Explicit opt-in fallback works
    call_count = 0
    with patch("urllib.request.urlopen", side_effect=side_effect):
        resp = safe_urlopen(req, allow_unverified_fallback=True)
        assert resp == mock_resp
        assert call_count == 2


def test_get_default_engine_hash_scales_with_ram():
    from opening_fenix.core.utils import get_default_engine_hash

    assert get_default_engine_hash(1024) == 64
    assert get_default_engine_hash(2048) == 128
    assert get_default_engine_hash(4096) == 256
    assert get_default_engine_hash(8192) == 512
    assert get_default_engine_hash(12288) == 512
    assert get_default_engine_hash(16384) == 1024
    assert get_default_engine_hash(24576) == 1024
    assert get_default_engine_hash(32768) == 2048
    assert get_default_engine_hash(65536) == 4096
    assert get_default_engine_hash(131072) == 4096
    assert get_default_engine_hash(0) == 256
    assert get_default_engine_hash(-512) == 256


def test_resolve_engine_hash_and_configured_hash(mock_user_dir, monkeypatch):
    from opening_fenix.core import utils as utils_mod

    monkeypatch.setattr(utils_mod, "get_system_ram_mb", lambda: 16384)
    assert utils_mod.resolve_engine_hash(None) == 1024
    assert utils_mod.resolve_engine_hash("auto") == 1024
    assert utils_mod.resolve_engine_hash("") == 1024
    assert utils_mod.resolve_engine_hash("0") == 1024
    assert utils_mod.resolve_engine_hash(512) == 512
    assert utils_mod.resolve_engine_hash("2048") == 2048
    assert utils_mod.resolve_engine_hash(8) == 16

    cfg_path = os.path.join(mock_user_dir, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({"engine_hash": "auto"}, f)
    assert utils_mod.get_configured_engine_hash() == 1024

    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({"engine_hash": 512}, f)
    assert utils_mod.get_configured_engine_hash() == 512


def test_clamp_engine_hash_to_available_ram():
    from opening_fenix.core.utils import clamp_engine_hash_to_available_ram

    assert clamp_engine_hash_to_available_ram(2048, avail_ram_mb=16384) == 2048
    assert clamp_engine_hash_to_available_ram(2048, avail_ram_mb=2048) == 512
    assert clamp_engine_hash_to_available_ram(2048, avail_ram_mb=400) == 64
    assert clamp_engine_hash_to_available_ram(2048, avail_ram_mb=32) == 16
    assert clamp_engine_hash_to_available_ram(1024, avail_ram_mb=0) == 1024


def test_migrate_legacy_engine_hash():
    from opening_fenix.core.utils import migrate_legacy_engine_hash

    cfg_legacy = {"engine_hash": "256"}
    assert migrate_legacy_engine_hash(cfg_legacy) is True
    assert cfg_legacy["engine_hash"] == "auto"
    assert cfg_legacy["engine_hash_auto_migrated"] is True
    assert migrate_legacy_engine_hash(cfg_legacy) is False

    cfg_missing = {}
    assert migrate_legacy_engine_hash(cfg_missing) is True
    assert cfg_missing["engine_hash"] == "auto"

    cfg_explicit = {"engine_hash": "1024"}
    assert migrate_legacy_engine_hash(cfg_explicit) is True
    assert cfg_explicit["engine_hash"] == "1024"
    assert cfg_explicit["engine_hash_auto_migrated"] is True


