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
