import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import chess
import chess.engine
import pytest
from PyQt6.QtWidgets import QComboBox, QLabel, QPushButton, QTableWidget

from opening_fenix.core.engine import EngineThread
from opening_fenix.core.services import cloud_eval_service
from opening_fenix.core.services.engine_cache_service import EngineCacheService
from opening_fenix.creator.tabs.editor_panel import EditorPanelMixin


START_FEN = chess.STARTING_FEN


@pytest.fixture(autouse=True)
def _reset_cloud_state():
    cloud_eval_service.reset_cloud_eval_state()
    yield
    cloud_eval_service.reset_cloud_eval_state()


class _FakeResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_engine_cache_multipv_roundtrip_and_non_downgrade(tmp_path):
    db_path = str(tmp_path / "engine_eval_cache.db")
    cache = EngineCacheService(db_path=db_path)
    try:
        local_3pv = [
            {"uci_moves": ["e2e4", "e7e5"], "cp": 30, "mate": None},
            {"uci_moves": ["d2d4", "d7d5"], "cp": 25, "mate": None},
            {"uci_moves": ["c2c4", "e7e5"], "cp": 20, "mate": None},
        ]
        assert cache.set_multipv(START_FEN, 20, local_3pv, source="local") is True
        cache.set_alternate_moves(START_FEN, 20, ["e2e4", "d2d4"], is_exhaustive=True, best_uci="e2e4")

        got = cache.get_multipv(START_FEN)
        assert got is not None
        assert got["depth"] == 20
        assert got["multipv_count"] == 3
        assert got["source"] == "local"

        # A deeper 1-PV cloud result must NOT overwrite a richer 3-PV local entry
        cloud_1pv = [{"uci_moves": ["e2e4", "c7c5"], "cp": 35, "mate": None}]
        assert cache.set_multipv(START_FEN, 45, cloud_1pv, source="lichess_cloud", knodes=12000) is False
        got_after_1pv = cache.get_multipv(START_FEN)
        assert got_after_1pv["multipv_count"] == 3
        assert got_after_1pv["source"] == "local"
        assert got_after_1pv["depth"] == 20

        # A deeper 3-PV cloud result SHOULD upgrade the entry
        cloud_3pv = [
            {"uci_moves": ["e2e4", "c7c5"], "cp": 32, "mate": None},
            {"uci_moves": ["d2d4", "g8f6"], "cp": 28, "mate": None},
            {"uci_moves": ["c2c4", "g8f6"], "cp": 22, "mate": None},
        ]
        assert cache.set_multipv(START_FEN, 44, cloud_3pv, source="lichess_cloud", knodes=98765) is True
        got_after_3pv = cache.get_multipv(START_FEN)
        assert got_after_3pv["depth"] == 44
        assert got_after_3pv["source"] == "lichess_cloud"
        assert got_after_3pv["knodes"] == 98765

        stats = cache.get_cache_stats()
        assert stats["total_positions"] == 1
        assert stats["multipv_positions"] == 1

        # Clearing MultiPV preserves alternate_moves and best_uci
        cache.clear_multipv_cache()
        assert cache.get_multipv(START_FEN) is None
        alt = cache.get_alternate_moves(START_FEN, min_depth=18, require_exhaustive=True)
        assert alt is not None
        assert "e2e4" in alt["good_moves"]
    finally:
        cache.close()


def test_cloud_eval_fetch_and_converters():
    payload = {
        "fen": START_FEN,
        "knodes": 54321,
        "depth": 44,
        "pvs": [
            {"moves": "e2e4 e7e5 g1f3 b8c6", "cp": 38},
            {"moves": "d2d4 d7d5 c2c4", "mate": 7},
        ],
    }
    with patch("urllib.request.urlopen", return_value=_FakeResponse(payload)):
        res = cloud_eval_service.fetch_lichess_cloud_eval(START_FEN, multipv=3, token="lip_validtoken123")

    assert res is not None
    assert res["depth"] == 44
    assert res["knodes"] == 54321
    assert res["source"] == "lichess_cloud"
    assert res["multipv_count"] == 2

    ui_lines = cloud_eval_service.format_cached_multipv_for_ui(START_FEN, res, max_lines=3)
    assert len(ui_lines) == 2
    assert ui_lines[0]["score"] == "+0.38"
    assert ui_lines[0]["first_uci"] == "e2e4"
    assert ui_lines[0]["pv"].startswith("e4 e5 Nf3 Nc6")
    assert ui_lines[1]["score"] == "M+7"
    assert ui_lines[1]["cp_val"] == 10000

    infos = cloud_eval_service.cached_lines_to_engine_infos(START_FEN, res)
    assert len(infos) == 2
    assert infos[0]["pv"][0].uci() == "e2e4"
    assert infos[0]["score"].white().score() == 38
    assert infos[1]["score"].is_mate() is True

    roundtrip = cloud_eval_service.engine_infos_to_cached_lines(infos)
    assert roundtrip[0]["cp"] == 38
    assert roundtrip[1]["mate"] == 7


def test_cloud_eval_404_negative_cache_429_and_error():
    err_404 = urllib.error.HTTPError("https://lichess.org/api/cloud-eval", 404, "Not Found", {}, io.BytesIO(b""))
    with patch("urllib.request.urlopen", side_effect=err_404) as mock_open:
        assert cloud_eval_service.fetch_lichess_cloud_eval(START_FEN, multipv=3) is None
        assert cloud_eval_service.fetch_lichess_cloud_eval(START_FEN, multipv=3) is None
        assert mock_open.call_count == 1

    cloud_eval_service.reset_cloud_eval_state()
    err_429 = urllib.error.HTTPError("https://lichess.org/api/cloud-eval", 429, "Too Many Requests", {}, io.BytesIO(b""))
    with patch("urllib.request.urlopen", side_effect=err_429) as mock_open:
        assert cloud_eval_service.fetch_lichess_cloud_eval(START_FEN, multipv=3) is None
        assert cloud_eval_service.fetch_lichess_cloud_eval(START_FEN, multipv=3) is None
        assert mock_open.call_count == 1

    cloud_eval_service.reset_cloud_eval_state()
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert cloud_eval_service.fetch_lichess_cloud_eval(START_FEN, multipv=3) is None


def test_engine_thread_infinite_and_clear_position():
    with patch("opening_fenix.core.engine.QThread"), patch("opening_fenix.core.engine.pyqtSignal"):
        t = EngineThread("fake/stockfish", threads=1, depth=20, multipv=2)
        t.info_signal = MagicMock()
        t.db_update_signal = MagicMock()
        t.analysis_finished_signal = MagicMock()
        t.cache_snapshot_signal = MagicMock()

        t.set_position(START_FEN, infinite=True)
        assert t._target_fen == START_FEN
        assert t._position_infinite is True
        assert t._force_restart is True

        # Navigating to another position resets infinite mode
        next_board = chess.Board(START_FEN)
        next_board.push_san("e4")
        t.set_position(next_board.fen())
        assert t._position_infinite is False

        t.clear_position()
        assert t._target_fen is None
        assert t.board is None
        assert t._position_infinite is False


def test_engine_thread_emits_cache_snapshot_on_completed_depth():
    with patch("opening_fenix.core.engine.QThread"), patch("opening_fenix.core.engine.pyqtSignal"):
        t = EngineThread("fake/stockfish", threads=1, depth=20, multipv=1)
        t.info_signal = MagicMock()
        t.db_update_signal = MagicMock()
        t.analysis_finished_signal = MagicMock()
        t.cache_snapshot_signal = MagicMock()
        t._effective_use_depth_limit = False
        t._last_snapshot_depth = 0
        t._throttle_timer = MagicMock()
        t._throttle_timer.hasExpired.return_value = False
        t._last_emit_time = MagicMock()

        board = chess.Board(START_FEN)
        info = {
            "depth": 20,
            "multipv": 1,
            "score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE),
            "pv": [chess.Move.from_uci("e2e4")],
        }
        t.process_info(info, board, actual_multipv=1)
        assert t.cache_snapshot_signal.emit.call_count == 1
        emitted_fen, emitted_depth, emitted_lines = t.cache_snapshot_signal.emit.call_args[0]
        assert emitted_fen == START_FEN
        assert emitted_depth == 20
        assert len(emitted_lines) == 1


class _DummyEditor(EditorPanelMixin):
    def __init__(self, cache: EngineCacheService):
        self._cache = cache
        self.config = {"engine_use_cache": True, "engine_use_cloud_eval": True}
        self.backend = MagicMock()
        self.backend.handle_engine_analysis_finished.return_value = False
        self.engine_thread = MagicMock()
        self.board_widget = MagicMock()
        self.board_widget.board = chess.Board(START_FEN)

        self.btn_engine_toggle = QPushButton()
        self.btn_engine_toggle.setCheckable(True)
        self.btn_engine_toggle.setChecked(True)

        self.combo_depth = QComboBox()
        self.combo_depth.addItems(["20", "30"])
        self.combo_depth.setCurrentText("20")

        self.combo_lines = QComboBox()
        self.combo_lines.addItems(["1", "2", "3"])
        self.combo_lines.setCurrentText("2")

        self.table_engine = QTableWidget(0, 3)
        self.engine_eval_bar = MagicMock()
        self.lbl_engine_big_score = QLabel("")
        self.lbl_engine_meta_sub = QLabel("")
        self.lbl_engine_source_badge = QLabel("")
        self.btn_engine_go_deeper = QPushButton("+")
        self.cloud_worker = MagicMock()

    def _get_engine_cache(self):
        return self._cache

    def _get_cloud_eval_worker(self):
        return self.cloud_worker


def test_editor_waterfall_cache_hit_and_go_deeper(qapp, tmp_path):
    cache = EngineCacheService(db_path=str(tmp_path / "cache.db"))
    try:
        cache.set_multipv(
            START_FEN,
            28,
            [
                {"uci_moves": ["e2e4", "e7e5"], "cp": 30, "mate": None},
                {"uci_moves": ["d2d4", "d7d5"], "cp": 24, "mate": None},
            ],
            source="local",
        )
        ed = _DummyEditor(cache)
        ed._request_engine_analysis(START_FEN)

        # Full cache hit skips Stockfish and Cloud, shows green CACHE badge and "+" button
        ed.engine_thread.set_position.assert_not_called()
        ed.engine_thread.clear_position.assert_called_once()
        ed.cloud_worker.request.assert_not_called()
        assert ed.table_engine.rowCount() == 2
        assert ed.lbl_engine_source_badge.text() == "· Cache"
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.btn_engine_go_deeper.isHidden() is False

        # Clicking "+" launches infinite local Stockfish analysis
        ed._on_engine_go_deeper_clicked()
        ed.engine_thread.set_position.assert_called_with(START_FEN, force_restart=True, infinite=True)
        assert ed.lbl_engine_source_badge.isHidden() is True
        assert ed.btn_engine_go_deeper.isHidden() is True
    finally:
        cache.close()


def test_editor_waterfall_cloud_hit_persists_and_feeds_backend(qapp, tmp_path):
    cache = EngineCacheService(db_path=str(tmp_path / "cache.db"))
    try:
        ed = _DummyEditor(cache)
        ed._request_engine_analysis(START_FEN)

        # Both cloud request AND local Stockfish start immediately in parallel
        ed.cloud_worker.request.assert_called_once()
        ed.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)
        req_id = ed._engine_cloud_req_id
        cloud_res = {
            "depth": 44,
            "knodes": 11111,
            "source": "lichess_cloud",
            "multipv_count": 2,
            "lines": [
                {"uci_moves": ["e2e4", "e7e5"], "cp": 38, "mate": None},
                {"uci_moves": ["d2d4", "d7d5"], "cp": 29, "mate": None},
            ],
        }
        ed._on_cloud_eval_ready(START_FEN, req_id, cloud_res)

        assert ed.lbl_engine_source_badge.text() == "· Cloud"
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.btn_engine_go_deeper.isHidden() is False
        ed.backend.handle_engine_analysis_finished.assert_called_once()
        # Sufficient cloud result stops the running local Stockfish
        ed.engine_thread.clear_position.assert_called_once()

        # Subsequent stale local Stockfish packet at lower depth must be ignored
        ed.update_engine_output([
            {"score": "+0.20", "depth": 18, "pv": "1. d4 d5", "first_uci": "d2d4"},
        ])
        assert ed.lbl_engine_source_badge.text() == "· Cloud"
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.table_engine.item(0, 1).text() == "44"

        stored = cache.get_multipv(START_FEN)
        assert stored is not None
        assert stored["source"] == "lichess_cloud"
        assert stored["depth"] == 44
    finally:
        cache.close()


def test_editor_waterfall_shallow_cloud_not_shown(qapp, tmp_path):
    cache = EngineCacheService(db_path=str(tmp_path / "cache.db"))
    try:
        ed = _DummyEditor(cache)
        ed._request_engine_analysis(START_FEN)
        req_id = ed._engine_cloud_req_id

        # Local Stockfish starts immediately without waiting for Lichess
        ed.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)

        # Shallow cloud result (depth 16 < target 20) must not be shown or stop/restart Stockfish
        shallow_res = {
            "depth": 16,
            "knodes": 5000,
            "source": "lichess_cloud",
            "multipv_count": 2,
            "lines": [
                {"uci_moves": ["e2e4", "e7e5"], "cp": 32, "mate": None},
                {"uci_moves": ["d2d4", "d7d5"], "cp": 25, "mate": None},
            ],
        }
        ed._on_cloud_eval_ready(START_FEN, req_id, shallow_res)

        assert ed.table_engine.rowCount() == 0
        assert ed.lbl_engine_source_badge.isHidden() is True
        assert ed.btn_engine_go_deeper.isHidden() is True
        assert ed.engine_thread.set_position.call_count == 1
        ed.engine_thread.clear_position.assert_not_called()

        # Sufficient depth (30 >= 20) but too few PVs (1 < 2) must also not be shown or stop/restart Stockfish
        few_pv_res = {
            "depth": 30,
            "knodes": 7000,
            "source": "lichess_cloud",
            "multipv_count": 1,
            "lines": [
                {"uci_moves": ["e2e4", "e7e5"], "cp": 35, "mate": None},
            ],
        }
        ed._on_cloud_eval_ready(START_FEN, req_id, few_pv_res)

        assert ed.table_engine.rowCount() == 0
        assert ed.lbl_engine_source_badge.isHidden() is True
        assert ed.btn_engine_go_deeper.isHidden() is True
        assert ed.engine_thread.set_position.call_count == 1
        ed.engine_thread.clear_position.assert_not_called()

        # Subsequent Tier 1 cache read of a shallow lichess_cloud entry must also not be shown
        cache2 = EngineCacheService(db_path=str(tmp_path / "cache2.db"))
        try:
            cache2.set_multipv(
                START_FEN,
                16,
                [
                    {"uci_moves": ["e2e4", "e7e5"], "cp": 32, "mate": None},
                    {"uci_moves": ["d2d4", "d7d5"], "cp": 25, "mate": None},
                ],
                source="lichess_cloud",
            )
            ed2 = _DummyEditor(cache2)
            ed2._request_engine_analysis(START_FEN)

            assert ed2.table_engine.rowCount() == 0
            assert ed2.lbl_engine_source_badge.isHidden() is True
            assert ed2.btn_engine_go_deeper.isHidden() is True
            ed2.cloud_worker.request.assert_called_once()
            ed2.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)
        finally:
            cache2.close()
    finally:
        cache.close()


def test_editor_waterfall_cloud_depth_buffer_plus_5(qapp, tmp_path):
    """Cloud evals require target_depth + 5 (25 for target 20); local cache uses target_depth (20)."""
    lines_2pv = [
        {"uci_moves": ["e2e4", "e7e5"], "cp": 35, "mate": None},
        {"uci_moves": ["d2d4", "d7d5"], "cp": 28, "mate": None},
    ]

    # 1. Live cloud eval at depth 24 (target 20 + 4): rejected, not shown, not cached, Stockfish continues
    cache = EngineCacheService(db_path=str(tmp_path / "buf_live_24.db"))
    try:
        ed = _DummyEditor(cache)
        ed._request_engine_analysis(START_FEN)
        req_id = ed._engine_cloud_req_id

        res_24 = {
            "depth": 24,
            "knodes": 8000,
            "source": "lichess_cloud",
            "multipv_count": 2,
            "lines": lines_2pv,
        }
        ed._on_cloud_eval_ready(START_FEN, req_id, res_24)

        assert ed.table_engine.rowCount() == 0
        assert ed.lbl_engine_source_badge.isHidden() is True
        assert ed.btn_engine_go_deeper.isHidden() is True
        ed.engine_thread.clear_position.assert_not_called()
        ed.backend.handle_engine_analysis_finished.assert_not_called()
        assert cache.get_multipv(START_FEN) is None

        # Local depth 20 can be cached cleanly without being blocked by the rejected cloud eval
        ed.on_engine_cache_snapshot(START_FEN, 20, [
            {"score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE), "pv": [chess.Move.from_uci("e2e4"), chess.Move.from_uci("e7e5")]},
            {"score": chess.engine.PovScore(chess.engine.Cp(18), chess.WHITE), "pv": [chess.Move.from_uci("d2d4"), chess.Move.from_uci("d7d5")]},
        ])
        stored_local = cache.get_multipv(START_FEN)
        assert stored_local is not None
        assert stored_local["source"] == "local"
        assert stored_local["depth"] == 20
    finally:
        cache.close()

    # 2. Tier 1 cached lichess_cloud entry at depth 24: not accepted, falls through to cloud + Stockfish
    cache_t1_24 = EngineCacheService(db_path=str(tmp_path / "buf_t1_24.db"))
    try:
        cache_t1_24.set_multipv(START_FEN, 24, lines_2pv, source="lichess_cloud")
        ed = _DummyEditor(cache_t1_24)
        ed._request_engine_analysis(START_FEN)

        assert ed.table_engine.rowCount() == 0
        assert ed.lbl_engine_source_badge.isHidden() is True
        assert ed.btn_engine_go_deeper.isHidden() is True
        ed.cloud_worker.request.assert_called_once()
        ed.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)
    finally:
        cache_t1_24.close()

    # 3. Live cloud eval at depth 25 (target 20 + 5): accepted, shown, cached, stops Stockfish
    cache_live_25 = EngineCacheService(db_path=str(tmp_path / "buf_live_25.db"))
    try:
        ed = _DummyEditor(cache_live_25)
        ed._request_engine_analysis(START_FEN)
        req_id = ed._engine_cloud_req_id

        res_25 = {
            "depth": 25,
            "knodes": 9000,
            "source": "lichess_cloud",
            "multipv_count": 2,
            "lines": lines_2pv,
        }
        ed._on_cloud_eval_ready(START_FEN, req_id, res_25)

        assert ed.lbl_engine_source_badge.text() == "· Cloud"
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.btn_engine_go_deeper.isHidden() is False
        ed.engine_thread.clear_position.assert_called_once()
        ed.backend.handle_engine_analysis_finished.assert_called_once()
        stored_cloud = cache_live_25.get_multipv(START_FEN)
        assert stored_cloud is not None
        assert stored_cloud["source"] == "lichess_cloud"
        assert stored_cloud["depth"] == 25
    finally:
        cache_live_25.close()

    # 4. Tier 1 cached lichess_cloud entry at depth 25: accepted and stops Stockfish
    cache_t1_25 = EngineCacheService(db_path=str(tmp_path / "buf_t1_25.db"))
    try:
        cache_t1_25.set_multipv(START_FEN, 25, lines_2pv, source="lichess_cloud")
        ed = _DummyEditor(cache_t1_25)
        ed._request_engine_analysis(START_FEN)

        assert ed.lbl_engine_source_badge.text() == "· Cloud"
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.btn_engine_go_deeper.isHidden() is False
        ed.cloud_worker.request.assert_not_called()
        ed.engine_thread.set_position.assert_not_called()
        ed.engine_thread.clear_position.assert_called_once()
    finally:
        cache_t1_25.close()

    # 5. Local cache at depth 20: still accepted without +5 buffer
    cache_local_20 = EngineCacheService(db_path=str(tmp_path / "buf_local_20.db"))
    try:
        cache_local_20.set_multipv(START_FEN, 20, lines_2pv, source="local")
        ed = _DummyEditor(cache_local_20)
        ed._request_engine_analysis(START_FEN)

        assert ed.lbl_engine_source_badge.text() == "· Cache"
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.btn_engine_go_deeper.isHidden() is False
        ed.cloud_worker.request.assert_not_called()
        ed.engine_thread.set_position.assert_not_called()
        ed.engine_thread.clear_position.assert_called_once()
    finally:
        cache_local_20.close()


def test_local_engine_id_tracking_and_upgrade(qapp, tmp_path):
    """Switching or upgrading the local engine invalidates old local cache and overwrites it."""
    lines_2pv = [
        {"uci_moves": ["e2e4", "e7e5"], "cp": 35, "mate": None},
        {"uci_moves": ["d2d4", "d7d5"], "cp": 28, "mate": None},
    ]
    sf18_infos = [
        {"score": chess.engine.PovScore(chess.engine.Cp(40), chess.WHITE), "pv": [chess.Move.from_uci("e2e4"), chess.Move.from_uci("e7e5")]},
        {"score": chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE), "pv": [chess.Move.from_uci("d2d4"), chess.Move.from_uci("d7d5")]},
    ]

    cache = EngineCacheService(db_path=str(tmp_path / "engine_id.db"))
    try:
        # Cached depth-25 eval produced by Stockfish 17
        assert cache.set_multipv(START_FEN, 25, lines_2pv, source="local", engine_id="Stockfish 17") is True

        # Matching engine (Stockfish 17) hits Tier 1 immediately
        ed_sf17 = _DummyEditor(cache)
        ed_sf17.engine_thread.engine_id = "Stockfish 17"
        ed_sf17._request_engine_analysis(START_FEN)
        assert ed_sf17.lbl_engine_source_badge.text() == "· Cache"
        assert ed_sf17.lbl_engine_source_badge.isHidden() is False
        ed_sf17.engine_thread.set_position.assert_not_called()
        ed_sf17.engine_thread.clear_position.assert_called_once()

        # Upgraded engine (Stockfish 18) rejects Stockfish 17 cache (not even as placeholder)
        ed_sf18 = _DummyEditor(cache)
        ed_sf18.engine_thread.engine_id = "Stockfish 18"
        ed_sf18._request_engine_analysis(START_FEN)
        assert ed_sf18.table_engine.rowCount() == 0
        assert ed_sf18.lbl_engine_source_badge.isHidden() is True
        assert ed_sf18.btn_engine_go_deeper.isHidden() is True
        ed_sf18.cloud_worker.request.assert_called_once()
        ed_sf18.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)

        # Stockfish 18 snapshot at lower depth (20 < 25) overwrites stale Stockfish 17 entry
        ed_sf18.on_engine_cache_snapshot(START_FEN, 20, sf18_infos)
        stored = cache.get_multipv(START_FEN)
        assert stored is not None
        assert stored["depth"] == 20
        assert stored["engine"] == "Stockfish 18"

        # Subsequent visit with Stockfish 18 hits Tier 1 immediately
        ed_sf18_next = _DummyEditor(cache)
        ed_sf18_next.engine_thread.engine_id = "Stockfish 18"
        ed_sf18_next._request_engine_analysis(START_FEN)
        assert ed_sf18_next.lbl_engine_source_badge.text() == "· Cache"
        assert ed_sf18_next.lbl_engine_source_badge.isHidden() is False
        ed_sf18_next.engine_thread.set_position.assert_not_called()
        ed_sf18_next.engine_thread.clear_position.assert_called_once()

        # Legacy local entry (engine=None) is also rejected when current engine is known and replaced
        legacy_cache = EngineCacheService(db_path=str(tmp_path / "legacy_engine_id.db"))
        try:
            assert legacy_cache.set_multipv(START_FEN, 25, lines_2pv, source="local", engine_id=None) is True
            assert legacy_cache.get_multipv(START_FEN)["engine"] is None

            ed_leg = _DummyEditor(legacy_cache)
            ed_leg.engine_thread.engine_id = "Stockfish 18"
            ed_leg._request_engine_analysis(START_FEN)
            assert ed_leg.table_engine.rowCount() == 0
            assert ed_leg.lbl_engine_source_badge.isHidden() is True
            ed_leg.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)

            ed_leg.on_engine_cache_snapshot(START_FEN, 20, sf18_infos)
            replaced = legacy_cache.get_multipv(START_FEN)
            assert replaced["depth"] == 20
            assert replaced["engine"] == "Stockfish 18"
        finally:
            legacy_cache.close()
    finally:
        cache.close()


def test_lichess_cloud_eval_expires_after_one_year(qapp, tmp_path):
    """Cached Lichess Cloud Eval entries expire after 365 days and are rechecked/overwritten."""
    import datetime
    import sqlite3
    from opening_fenix.core.services.cloud_eval_service import is_cloud_eval_expired
    from opening_fenix.core.services.engine_cache_service import _clean_fen

    clean_start_fen = _clean_fen(START_FEN)

    now = datetime.datetime(2027, 1, 2, 12, 0, 0, tzinfo=datetime.timezone.utc)
    ts_364 = (now - datetime.timedelta(days=364)).strftime("%Y-%m-%d %H:%M:%S")
    ts_365 = (now - datetime.timedelta(days=365)).strftime("%Y-%m-%d %H:%M:%S")
    ts_400 = (now - datetime.timedelta(days=400)).strftime("%Y-%m-%d %H:%M:%S")
    ts_100 = (now - datetime.timedelta(days=100)).strftime("%Y-%m-%d %H:%M:%S")

    assert is_cloud_eval_expired(ts_364, now=now) is False
    assert is_cloud_eval_expired(ts_365, now=now) is True
    assert is_cloud_eval_expired(None, now=now) is True
    assert is_cloud_eval_expired("", now=now) is True
    assert is_cloud_eval_expired("not-a-timestamp", now=now) is True

    lines_2pv = [
        {"uci_moves": ["e2e4", "e7e5"], "cp": 35, "mate": None},
        {"uci_moves": ["d2d4", "d7d5"], "cp": 28, "mate": None},
    ]

    cache = EngineCacheService(db_path=str(tmp_path / "cloud_expiry.db"))
    try:
        assert cache.set_multipv(START_FEN, 45, lines_2pv, source="lichess_cloud", knodes=50000) is True

        # Backdate to 400 days ago (older than 1 year)
        conn = sqlite3.connect(str(tmp_path / "cloud_expiry.db"))
        with conn:
            conn.execute(
                "UPDATE engine_evals SET multipv_updated_at = ?, updated_at = ? WHERE fen = ?",
                (ts_400, ts_400, clean_start_fen),
            )
        conn.close()
        cache._multipv_cache.clear()

        ed_exp = _DummyEditor(cache)
        ed_exp._request_engine_analysis(START_FEN)
        assert ed_exp.table_engine.rowCount() == 0
        assert ed_exp.lbl_engine_source_badge.isHidden() is True
        ed_exp.cloud_worker.request.assert_called_once()
        ed_exp.engine_thread.set_position.assert_called_once_with(START_FEN, force_restart=True, infinite=False)

        # Fresh cloud eval (depth 30 < old depth 45) overwrites expired cloud eval and refreshes timestamp
        req_id = ed_exp._engine_cloud_req_id
        ed_exp._on_cloud_eval_ready(START_FEN, req_id, {
            "depth": 30,
            "knodes": 12000,
            "source": "lichess_cloud",
            "multipv_count": 2,
            "lines": lines_2pv,
        })
        refreshed = cache.get_multipv(START_FEN)
        assert refreshed is not None
        assert refreshed["source"] == "lichess_cloud"
        assert refreshed["depth"] == 30
        assert is_cloud_eval_expired(refreshed["updated_at"]) is False

        # Subsequent visit hits Tier 1 cache immediately
        ed_fresh = _DummyEditor(cache)
        ed_fresh._request_engine_analysis(START_FEN)
        assert ed_fresh.lbl_engine_source_badge.text() == "· Cloud"
        assert ed_fresh.lbl_engine_source_badge.isHidden() is False
        ed_fresh.cloud_worker.request.assert_not_called()
        ed_fresh.engine_thread.set_position.assert_not_called()
        ed_fresh.engine_thread.clear_position.assert_called_once()

        # Cloud eval from 100 days ago is NOT expired and hits Tier 1 immediately
        fresh_ts_db = str(tmp_path / "cloud_100d.db")
        cache_100 = EngineCacheService(db_path=fresh_ts_db)
        try:
            assert cache_100.set_multipv(START_FEN, 40, lines_2pv, source="lichess_cloud") is True
            conn = sqlite3.connect(fresh_ts_db)
            with conn:
                conn.execute(
                    "UPDATE engine_evals SET multipv_updated_at = ?, updated_at = ? WHERE fen = ?",
                    (ts_100, ts_100, clean_start_fen),
                )
            conn.close()
            cache_100._multipv_cache.clear()
            ed_100 = _DummyEditor(cache_100)
            ed_100._request_engine_analysis(START_FEN)
            assert ed_100.lbl_engine_source_badge.text() == "· Cloud"
            assert ed_100.lbl_engine_source_badge.isHidden() is False
            ed_100.cloud_worker.request.assert_not_called()
            ed_100.engine_thread.set_position.assert_not_called()
            ed_100.engine_thread.clear_position.assert_called_once()
        finally:
            cache_100.close()
    finally:
        cache.close()


def test_toggle_engine_click_toggles_button_and_respects_disabled(qapp, tmp_path):
    cache = EngineCacheService(db_path=str(tmp_path / "cache.db"))
    try:
        ed = _DummyEditor(cache)
        ed.btn_engine_toggle.setChecked(False)
        ed.toggle_engine_click()
        assert ed.btn_engine_toggle.isChecked() is True

        ed.toggle_engine_click()
        assert ed.btn_engine_toggle.isChecked() is False

        ed.btn_engine_toggle.setEnabled(False)
        ed.toggle_engine_click()
        assert ed.btn_engine_toggle.isChecked() is False
    finally:
        cache.close()


def test_cloud_sync_merge_engine_cache_preserves_and_upgrades_multipv(tmp_path):
    import sqlite3
    from opening_fenix.core.services.cloud_sync_service import (
        CloudSyncService,
        _merge_engine_cache_dbs,
    )

    # 1. Delta bootstrap onto a fresh DB preserves all 5 multipv_* columns
    delta_db = tmp_path / "delta_cache.db"
    mpv_json = json.dumps([{"uci_moves": ["e2e4", "e7e5"], "cp": 35, "mate": None}])
    cols = [
        "fen", "depth", "best_uci", "eval_json", "alternate_moves_json",
        "alternates_depth", "alternates_exhaustive", "multipv_lines_json",
        "multipv_depth", "multipv_count", "multipv_source", "multipv_knodes",
        "updated_at",
    ]
    rows = [[
        START_FEN, 22, "e2e4", '{"cp":35}', None,
        None, 0, mpv_json,
        40, 2, "lichess_cloud", 9999,
        "2026-12-29T10:00:00",
    ]]
    merged_count = CloudSyncService._merge_engine_cache_delta_rows(str(delta_db), cols, rows)
    assert merged_count == 1

    conn = sqlite3.connect(str(delta_db))
    row = conn.execute(
        "SELECT depth, best_uci, multipv_lines_json, multipv_depth, multipv_count, multipv_source, multipv_knodes "
        "FROM engine_evals WHERE fen = ?",
        (START_FEN,),
    ).fetchone()
    conn.close()
    assert row == (22, "e2e4", mpv_json, 40, 2, "lichess_cloud", 9999)

    # 2. Deeper single-PV delta does NOT wipe existing MultiPV columns
    legacy_cols = ["fen", "depth", "best_uci", "eval_json", "updated_at"]
    legacy_rows = [[START_FEN, 30, "d2d4", '{"cp":25}', "2026-12-29T10:05:00"]]
    assert CloudSyncService._merge_engine_cache_delta_rows(str(delta_db), legacy_cols, legacy_rows) == 1

    conn = sqlite3.connect(str(delta_db))
    row = conn.execute(
        "SELECT depth, best_uci, multipv_lines_json, multipv_depth, multipv_count, multipv_source "
        "FROM engine_evals WHERE fen = ?",
        (START_FEN,),
    ).fetchone()
    conn.close()
    assert row == (30, "d2d4", mpv_json, 40, 2, "lichess_cloud")

    # 3. Deeper MultiPV delta upgrades MultiPV fields cleanly
    mpv_json_2 = json.dumps([
        {"uci_moves": ["e2e4", "e7e5"], "cp": 38, "mate": None},
        {"uci_moves": ["d2d4", "d7d5"], "cp": 31, "mate": None},
    ])
    mpv_rows_2 = [[
        START_FEN, 20, "e2e4", '{"cp":38}', None,
        None, 0, mpv_json_2,
        45, 3, "local", 12345,
        "2026-12-29T10:10:00",
    ]]
    assert CloudSyncService._merge_engine_cache_delta_rows(str(delta_db), cols, mpv_rows_2) == 1

    conn = sqlite3.connect(str(delta_db))
    row = conn.execute(
        "SELECT depth, best_uci, multipv_lines_json, multipv_depth, multipv_count, multipv_source, multipv_knodes "
        "FROM engine_evals WHERE fen = ?",
        (START_FEN,),
    ).fetchone()
    conn.close()
    assert row == (30, "d2d4", mpv_json_2, 45, 3, "local", 12345)

    # 4. Full DB merge keeps Cloud MultiPV when local DB only has deeper single-PV row
    local_db = tmp_path / "local_single.db"
    merged_db = tmp_path / "merged.db"
    lconn = sqlite3.connect(str(local_db))
    lconn.execute(
        "CREATE TABLE engine_evals (fen TEXT PRIMARY KEY, depth INTEGER NOT NULL, best_uci TEXT NOT NULL, eval_json TEXT)"
    )
    lconn.execute(
        "INSERT INTO engine_evals (fen, depth, best_uci, eval_json) VALUES (?, ?, ?, ?)",
        (START_FEN, 36, "c2c4", '{"cp":18}'),
    )
    lconn.commit()
    lconn.close()

    assert _merge_engine_cache_dbs(str(local_db), str(delta_db), str(merged_db)) is True
    mconn = sqlite3.connect(str(merged_db))
    mrow = mconn.execute(
        "SELECT depth, best_uci, multipv_lines_json, multipv_depth, multipv_count, multipv_source "
        "FROM engine_evals WHERE fen = ?",
        (START_FEN,),
    ).fetchone()
    mconn.close()
    assert mrow == (36, "c2c4", mpv_json_2, 45, 3, "local")


def test_engine_cache_migrates_legacy_db_and_handles_corrupt_multipv_json(tmp_path):
    import sqlite3

    db_path = tmp_path / "legacy_cache.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE engine_evals (
            fen TEXT PRIMARY KEY,
            depth INTEGER NOT NULL,
            best_uci TEXT NOT NULL,
            eval_json TEXT,
            alternate_moves_json TEXT,
            alternates_depth INTEGER,
            alternates_exhaustive INTEGER DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "INSERT INTO engine_evals (fen, depth, best_uci, eval_json, alternate_moves_json, alternates_depth) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -", 20, "e2e4", '{"cp":30}', '[{"uci":"d2d4"}]', 18),
    )
    conn.commit()
    conn.close()

    cache = EngineCacheService(db_path=str(db_path))
    try:
        conn = sqlite3.connect(str(db_path))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(engine_evals)").fetchall()}
        conn.close()
        for needed in (
            "multipv_lines_json",
            "multipv_depth",
            "multipv_count",
            "multipv_source",
            "multipv_knodes",
        ):
            assert needed in cols

        assert cache.get_best_move(START_FEN, min_depth=20) == "e2e4"
        assert cache.set_multipv(START_FEN, 24, [{"uci_moves": ["e2e4", "e7e5"], "cp": 35, "mate": None}], source="local") is True
        got = cache.get_multipv(START_FEN)
        assert got is not None and got["depth"] == 24

        # Corrupt JSON & empty list handled cleanly
        for bad_val in ("{bad json", "[]"):
            conn = sqlite3.connect(str(db_path))
            conn.execute("UPDATE engine_evals SET multipv_lines_json = ? WHERE fen = ?", (bad_val, "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"))
            conn.commit()
            conn.close()
            cache._multipv_cache.clear()
            assert cache.get_multipv(START_FEN) is None

        # Subsequent write overwrites cleanly
        assert cache.set_multipv(START_FEN, 26, [{"uci_moves": ["d2d4", "d7d5"], "cp": 28, "mate": None}], source="local") is True
        assert cache.get_multipv(START_FEN)["depth"] == 26
    finally:
        cache.close()


def test_engine_cache_set_multipv_upgrade_matrix_and_local_cache_consistency(tmp_path):
    import sqlite3

    db_path = tmp_path / "matrix_cache.db"
    cache = EngineCacheService(db_path=str(db_path))
    try:
        # Invalid inputs rejected
        assert cache.set_multipv(START_FEN, 0, [{"uci_moves": ["e2e4"], "cp": 10}]) is False
        assert cache.set_multipv(START_FEN, 20, []) is False
        assert cache.set_multipv(START_FEN, 20, [{"uci_moves": [""], "cp": 10}]) is False

        def _lines(n, first="e2e4"):
            base = [first, "d2d4", "c2c4", "g1f3", "b1c3"]
            return [{"uci_moves": [base[i]], "cp": 30 - i, "mate": None} for i in range(n)]

        # 2-PV d20 -> 3-PV d20 widens coverage
        assert cache.set_multipv(START_FEN, 20, _lines(2, "e2e4"), source="local") is True
        assert cache.set_multipv(START_FEN, 20, _lines(3, "e2e4"), source="local") is True
        assert cache.get_multipv(START_FEN)["multipv_count"] == 3

        # 3-PV d20 -> 2-PV d45 does NOT overwrite MultiPV, yet updates single-PV depth & best_uci
        # Seed _local_cache first to verify invalidation fixes staleness
        assert cache.get_best_move(START_FEN, min_depth=18) == "e2e4"
        assert cache.set_multipv(START_FEN, 45, _lines(2, "d2d4"), source="local") is False
        assert cache.get_multipv(START_FEN)["multipv_count"] == 3
        assert cache.get_multipv(START_FEN)["depth"] == 20
        assert cache.get_best_move(START_FEN, min_depth=40) == "d2d4"

        # SQLite confirms single-PV upgrade
        conn = sqlite3.connect(str(db_path))
        row = conn.execute("SELECT depth, best_uci FROM engine_evals WHERE fen = ?", ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -",)).fetchone()
        conn.close()
        assert row == (45, "d2d4")

        # 5-PV d20 -> 3-PV d44 replaces (new_count >= 3 and depth > prev_mpv_depth)
        fen2 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
        assert cache.set_multipv(fen2, 20, _lines(5, "g1f3"), source="local") is True
        assert cache.set_multipv(fen2, 44, _lines(3, "g1f3"), source="lichess_cloud") is True
        got2 = cache.get_multipv(fen2)
        assert got2["depth"] == 44 and got2["multipv_count"] == 3

        # Deep-copy isolation
        got2["lines"][0]["uci_moves"].append("h2h4")
        assert "h2h4" not in cache.get_multipv(fen2)["lines"][0]["uci_moves"]
    finally:
        cache.close()


def test_cloud_eval_worker_supersedes_pending_requests_and_stops_cleanly(qapp, monkeypatch):
    import threading
    import time
    from opening_fenix.core.services import cloud_eval_service as ces

    fen1 = START_FEN
    fen2 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    fen3 = "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    fen4 = "rnbqkbnr/pppp1ppp/4p3/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"

    entered_first = threading.Event()
    release_first = threading.Event()
    entered_cancel = threading.Event()
    release_cancel = threading.Event()
    fetched = []

    def fake_fetch(fen, multipv=1, token=None, timeout=5.0):
        fetched.append(fen)
        if fen == fen1:
            entered_first.set()
            release_first.wait(timeout=2.0)
        elif fen == fen4:
            entered_cancel.set()
            release_cancel.wait(timeout=2.0)
        return {"depth": 30, "knodes": 1000, "source": "lichess_cloud", "multipv_count": 1, "lines": [{"uci_moves": ["e2e4"], "cp": 20, "mate": None}]}

    monkeypatch.setattr(ces, "fetch_lichess_cloud_eval", fake_fetch)
    worker = ces.CloudEvalWorker()
    emitted = []
    worker.cloud_eval_ready.connect(lambda f, rid, res: emitted.append((f, rid, res)))
    worker.start()
    try:
        worker.request(fen1, 2, 1)
        assert entered_first.wait(timeout=2.0)
        worker.request(fen2, 2, 2)
        worker.request(fen3, 2, 3)
        release_first.set()

        deadline = time.monotonic() + 2.0
        while len(emitted) < 2 and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)

        assert fen2 not in fetched
        assert [(f, rid) for f, rid, _ in emitted] == [(fen1, 1), (fen3, 3)]

        # Stop while request is in-flight must not emit canceled result
        emitted.clear()
        worker.request(fen4, 2, 4)
        assert entered_cancel.wait(timeout=2.0)
        stop_done = threading.Event()
        stopper = threading.Thread(target=lambda: (worker.stop(), stop_done.set()))
        stopper.start()
        time.sleep(0.05)
        release_cancel.set()
        assert stop_done.wait(timeout=2.5)
        qapp.processEvents()
        assert emitted == []
        assert worker.wait(2000) is True
    finally:
        release_first.set()
        release_cancel.set()
        if worker.isRunning():
            worker.stop()
            worker.wait(1000)


def test_cloud_eval_http_status_malformed_json_clamping_and_black_pov(monkeypatch):
    import io
    import urllib.error
    import urllib.parse
    import urllib.request
    from opening_fenix.core.services import cloud_eval_service as ces

    ces.reset_cloud_eval_state()
    captured_reqs = []
    behavior = {"mode": "ok", "body": b'{"depth": 32, "knodes": 500, "pvs": [{"moves": "e2e4 e7e5", "cp": 25}]}'}
    fake_now = [1000.0]
    monkeypatch.setattr(ces.time, "monotonic", lambda: fake_now[0])

    class _FakeResp:
        def __init__(self, raw):
            self._buf = io.BytesIO(raw)
        def read(self):
            return self._buf.read()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=5.0):
        captured_reqs.append(req)
        mode = behavior["mode"]
        if mode == "http_err":
            raise urllib.error.HTTPError(req.full_url, behavior["code"], "err", {}, None)
        return _FakeResp(behavior["body"])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    # Clamping & Authorization header
    assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=0, token="lip_abc") is not None
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(captured_reqs[-1].full_url).query)
    assert qs["multiPv"] == ["1"]
    assert captured_reqs[-1].get_header("Authorization") == "Bearer lip_abc"

    assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=9, token="YOUR_TOKEN_HERE") is not None
    qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(captured_reqs[-1].full_url).query)
    assert qs2["multiPv"] == ["5"]
    assert captured_reqs[-1].get_header("Authorization") is None

    # 500 and 401 do NOT negative-cache
    for code in (500, 401):
        behavior["mode"] = "http_err"
        behavior["code"] = code
        before = len(captured_reqs)
        assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=1) is None
        assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=1) is None
        assert len(captured_reqs) == before + 2

    # 404 negative cache expires after TTL
    ces.reset_cloud_eval_state()
    behavior["mode"] = "http_err"
    behavior["code"] = 404
    before = len(captured_reqs)
    assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=1) is None
    assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=1) is None
    assert len(captured_reqs) == before + 1
    fake_now[0] += ces._NOT_FOUND_TTL_SECONDS + 1.0
    assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=1) is None
    assert len(captured_reqs) == before + 2

    # 429 cooldown expires (use a fresh FEN not in 404 cache)
    fen_429 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    behavior["code"] = 429
    before = len(captured_reqs)
    assert ces.fetch_lichess_cloud_eval(fen_429, multipv=1) is None
    assert ces.fetch_lichess_cloud_eval(fen_429, multipv=1) is None
    assert len(captured_reqs) == before + 1
    fake_now[0] += ces._RATE_LIMIT_COOLDOWN_SECONDS + 1.0
    behavior["mode"] = "ok"
    assert ces.fetch_lichess_cloud_eval(fen_429, multipv=1) is not None
    assert len(captured_reqs) == before + 2

    # Malformed JSON / depth <= 0 / empty pvs
    for bad_body in (
        b"{invalid",
        b"[]",
        b'{"depth": 0, "pvs": [{"moves": "e2e4", "cp": 10}]}',
        b'{"depth": 30, "pvs": []}',
    ):
        behavior["body"] = bad_body
        assert ces.fetch_lichess_cloud_eval(START_FEN, multipv=1) is None

    # Black-to-move POV normalization & mate formatting
    black_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    info = {
        "score": chess.engine.PovScore(chess.engine.Cp(-120), chess.BLACK),
        "pv": [chess.Move.from_uci("e7e5"), chess.Move.from_uci("g1f3")],
    }
    cached = ces.engine_infos_to_cached_lines([info])
    assert cached[0]["cp"] == 120
    ui_rows = ces.format_cached_multipv_for_ui(
        black_fen,
        {
            "depth": 24,
            "lines": [{"uci_moves": ["e7e5", "g1f3"], "cp": None, "mate": -3}],
        },
        max_lines=2,
    )
    assert ui_rows[0]["score"] == "M-3"
    assert ui_rows[0]["cp_val"] == -10000


def test_editor_waterfall_async_races_placeholder_takeover_and_toggles(qapp, tmp_path):
    cache = EngineCacheService(db_path=str(tmp_path / "race_cache.db"))
    try:
        cache.set_multipv(
            START_FEN,
            18,
            [{"uci_moves": ["e2e4", "e7e5"], "cp": 25, "mate": None}],
            source="local",
        )
        ed = _DummyEditor(cache)
        ed._request_engine_analysis(START_FEN)

        # Shallow local placeholder renders badge, hides "+", starts both Cloud + Stockfish
        assert ed.lbl_engine_source_badge.isHidden() is False
        assert ed.btn_engine_go_deeper.isHidden() is True
        ed.cloud_worker.request.assert_called_once()
        ed.engine_thread.set_position.assert_called_once()

        # Placeholder & shallow live depth-10 (1-PV) do NOT clobber depth-18 placeholder
        ed.update_engine_output(["Analysiert..."])
        assert ed._engine_placeholder_depth == 18
        ed.update_engine_output([{"score": "+0.10", "depth": 10, "pv": "1. d4", "first_uci": "d2d4"}])
        assert ed._engine_placeholder_depth == 18

        # Live depth-12 with 2-PV takes over
        ed.update_engine_output([
            {"score": "+0.30", "depth": 12, "pv": "1. e4 e5", "first_uci": "e2e4"},
            {"score": "+0.25", "depth": 12, "pv": "1. d4 d5", "first_uci": "d2d4"},
        ])
        assert ed._engine_placeholder_depth == 0
        assert ed.lbl_engine_source_badge.isHidden() is True

        # Cloud eval below live depth is ignored
        req_id = ed._engine_cloud_req_id
        ed._engine_live_depth = 45
        ed.engine_thread.clear_position.reset_mock()
        ed._on_cloud_eval_ready(START_FEN, req_id, {
            "depth": 44, "knodes": 1000, "source": "lichess_cloud", "multipv_count": 2,
            "lines": [{"uci_moves": ["e2e4"], "cp": 20, "mate": None}, {"uci_moves": ["d2d4"], "cp": 15, "mate": None}],
        })
        ed.engine_thread.clear_position.assert_not_called()

        # Stale req_id and infinite mode ignore cloud eval
        ed._engine_live_depth = 0
        ed._on_cloud_eval_ready(START_FEN, req_id - 1, {
            "depth": 50, "knodes": 1000, "source": "lichess_cloud", "multipv_count": 2,
            "lines": [{"uci_moves": ["e2e4"], "cp": 20, "mate": None}, {"uci_moves": ["d2d4"], "cp": 15, "mate": None}],
        })
        ed.engine_thread.clear_position.assert_not_called()

        # Config toggles: cache=False skips Tier 1, cloud=False skips cloud
        ed_no = _DummyEditor(cache)
        ed_no.config = {"engine_use_cache": False, "engine_use_cloud_eval": False}
        ed_no._request_engine_analysis(START_FEN)
        ed_no.cloud_worker.request.assert_not_called()
        assert ed_no.lbl_engine_source_badge.isHidden() is True

        # Cache snapshot persists (non-downgrade: 22 < 44 stays 44; 50 >= 2-PV upgrades) & clear cache removes entries
        ed.on_engine_cache_snapshot(START_FEN, 22, [
            {"score": chess.engine.PovScore(chess.engine.Cp(18), chess.WHITE), "pv": [chess.Move.from_uci("c2c4"), chess.Move.from_uci("e7e5")]},
        ])
        assert cache.get_multipv(START_FEN)["depth"] == 44
        ed.on_engine_cache_snapshot(START_FEN, 50, [
            {"score": chess.engine.PovScore(chess.engine.Cp(18), chess.WHITE), "pv": [chess.Move.from_uci("c2c4"), chess.Move.from_uci("e7e5")]},
            {"score": chess.engine.PovScore(chess.engine.Cp(12), chess.WHITE), "pv": [chess.Move.from_uci("d2d4"), chess.Move.from_uci("d7d5")]},
        ])
        assert cache.get_multipv(START_FEN)["depth"] == 50
        ed._on_clear_engine_cache_clicked()
        assert cache.get_multipv(START_FEN) is None

        # on_engine_analysis_finished exposes "+" go-deeper button
        ed.on_engine_analysis_finished(START_FEN, 20, [])
        assert ed.btn_engine_go_deeper.isHidden() is False
    finally:
        cache.close()


def test_engine_thread_infinite_toggle_restart():
    from opening_fenix.core.engine import EngineThread

    et = EngineThread(engine_path="nonexistent")
    et.set_position(START_FEN, infinite=True)
    assert et._target_fen == START_FEN
    assert et._position_infinite is True
    et._force_restart = False
    # Same FEN + same infinite flag -> no restart
    et.set_position(START_FEN, infinite=True)
    assert et._force_restart is False
    # Flipping infinite flag -> triggers restart
    et.set_position(START_FEN, infinite=False)
    assert et._force_restart is True
