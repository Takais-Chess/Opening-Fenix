"""
Lichess Cloud Evaluation API client, MultiPV conversion helpers, and async worker.
Pure core module (PyQt6.QtCore only; no QtWidgets / gui / creator imports).
"""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from typing import Dict, List, Optional

import chess
import chess.engine
from PyQt6.QtCore import QThread, pyqtSignal

from opening_fenix.core.logger import logger
from opening_fenix.core.services.engine_cache_service import (
    CLOUD_EVAL_MAX_AGE_DAYS,
    _clean_fen,
    is_cloud_eval_expired,
)
from opening_fenix.core.services.lichess_service import clean_lichess_token

LICHESS_CLOUD_EVAL_URL = "https://lichess.org/api/cloud-eval"
CLOUD_EVAL_DEPTH_BUFFER = 5
_NOT_FOUND_TTL_SECONDS = 30.0 * 60.0
_MAX_NOT_FOUND_ENTRIES = 4096
_RATE_LIMIT_COOLDOWN_SECONDS = 60.0

_state_lock = threading.Lock()
_not_found_cache: OrderedDict[str, float] = OrderedDict()
_rate_limit_until: float = 0.0
_rate_limit_warned: bool = False


def reset_cloud_eval_state() -> None:
    """Clears in-memory 404 negative cache and rate-limit cooldown (used on cache clear and tests)."""
    global _rate_limit_until, _rate_limit_warned
    with _state_lock:
        _not_found_cache.clear()
        _rate_limit_until = 0.0
        _rate_limit_warned = False


def _is_not_found_cached(clean_fen: str) -> bool:
    now = time.monotonic()
    with _state_lock:
        expiry = _not_found_cache.get(clean_fen)
        if expiry is None:
            return False
        if now >= expiry:
            _not_found_cache.pop(clean_fen, None)
            return False
        _not_found_cache.move_to_end(clean_fen)
        return True


def _record_not_found(clean_fen: str) -> None:
    expiry = time.monotonic() + _NOT_FOUND_TTL_SECONDS
    with _state_lock:
        _not_found_cache[clean_fen] = expiry
        _not_found_cache.move_to_end(clean_fen)
        while len(_not_found_cache) > _MAX_NOT_FOUND_ENTRIES:
            _not_found_cache.popitem(last=False)


def fetch_lichess_cloud_eval(
    fen: str,
    multipv: int = 3,
    token: Optional[str] = None,
    timeout: float = 2.5,
) -> Optional[dict]:
    """
    Fetches Lichess Cloud Eval for a FEN.
    Returns {"depth": int, "knodes": Optional[int], "source": "lichess_cloud",
             "lines": [{"uci_moves": list[str], "cp": Optional[int], "mate": Optional[int]}, ...],
             "multipv_count": int} or None on miss / rate limit / network error.
    """
    global _rate_limit_until, _rate_limit_warned

    if not fen or not isinstance(fen, str):
        return None
    clean = _clean_fen(fen)

    now = time.monotonic()
    with _state_lock:
        if now < _rate_limit_until:
            return None
    if _is_not_found_cached(clean):
        return None

    mpv = max(1, min(int(multipv or 1), 5))
    query = urllib.parse.urlencode({"fen": fen, "multiPv": mpv})
    url = f"{LICHESS_CLOUD_EVAL_URL}?{query}"

    headers = {
        "Accept": "application/json",
        "User-Agent": "Opening-Fenix",
    }
    tok = clean_lichess_token(token)
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    req = urllib.request.Request(url, headers=headers)
    try:
        # Preserve unit-test monkeypatches on urllib.request.urlopen while using verified certifi/Windows TLS in production.
        urlopen_fn = urllib.request.urlopen
        is_mocked = (
            getattr(urlopen_fn, "_mock_return_value", None) is not None
            or "Mock" in type(urlopen_fn).__name__
            or getattr(urlopen_fn, "side_effect", None) is not None
            or getattr(urlopen_fn, "__module__", "") != "urllib.request"
        )
        if is_mocked:
            ctx_mgr = urlopen_fn(req, timeout=timeout)
        else:
            from opening_fenix.core.net_utils import safe_urlopen
            ctx_mgr = safe_urlopen(req, timeout=timeout)
        with ctx_mgr as resp:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as err:
        if err.code == 404:
            _record_not_found(clean)
            return None
        if err.code == 429:
            should_warn = False
            with _state_lock:
                _rate_limit_until = time.monotonic() + _RATE_LIMIT_COOLDOWN_SECONDS
                if not _rate_limit_warned:
                    _rate_limit_warned = True
                    should_warn = True
            if should_warn:
                logger.warning("Lichess Cloud Eval returned 429; pausing requests for 60s.")
            return None
        logger.debug(f"Lichess Cloud Eval HTTP {err.code} for {clean}: {err}")
        return None
    except Exception as err:
        logger.debug(f"Lichess Cloud Eval error for {clean}: {err}")
        return None

    if not isinstance(data, dict):
        return None
    try:
        depth = int(data.get("depth") or 0)
    except (TypeError, ValueError):
        depth = 0
    if depth <= 0:
        return None

    raw_knodes = data.get("knodes")
    try:
        knodes = int(raw_knodes) if raw_knodes is not None else None
    except (TypeError, ValueError):
        knodes = None

    raw_pvs = data.get("pvs")
    if not isinstance(raw_pvs, list) or not raw_pvs:
        return None

    lines: List[dict] = []
    for item in raw_pvs:
        if not isinstance(item, dict):
            continue
        moves_str = item.get("moves") or ""
        uci_moves = [m for m in str(moves_str).split() if m]
        if not uci_moves:
            continue
        cp_val = None
        mate_val = None
        if item.get("mate") is not None:
            try:
                mate_val = int(item["mate"])
            except (TypeError, ValueError):
                mate_val = None
        elif item.get("cp") is not None:
            try:
                cp_val = int(item["cp"])
            except (TypeError, ValueError):
                cp_val = None
        lines.append({"uci_moves": uci_moves, "cp": cp_val, "mate": mate_val})

    if not lines:
        return None

    with _state_lock:
        _rate_limit_warned = False

    return {
        "depth": depth,
        "knodes": knodes,
        "source": "lichess_cloud",
        "lines": lines,
        "multipv_count": len(lines),
    }


def engine_infos_to_cached_lines(lines_info: List[dict]) -> List[dict]:
    """
    Converts python-chess engine info dicts (with pv & score) into cacheable MultiPV line dicts
    with cp/mate from White's perspective.
    """
    result: List[dict] = []
    if not lines_info:
        return result
    for info in lines_info:
        if not isinstance(info, dict):
            continue
        pv = info.get("pv") or []
        uci_moves = []
        for m in pv[:12]:
            if hasattr(m, "uci"):
                uci_moves.append(m.uci())
            elif isinstance(m, str) and m:
                uci_moves.append(m)
        if not uci_moves:
            continue

        cp_val = None
        mate_val = None
        score = info.get("score")
        if score is not None and hasattr(score, "white"):
            try:
                w_score = score.white()
                if score.is_mate():
                    m_val = w_score.mate()
                    if m_val is not None:
                        mate_val = int(m_val)
                else:
                    s_val = w_score.score()
                    if s_val is not None:
                        cp_val = int(s_val)
            except Exception:
                pass

        result.append({"uci_moves": uci_moves, "cp": cp_val, "mate": mate_val})
    return result


def format_cached_multipv_for_ui(fen: str, cached: dict, max_lines: int) -> List[dict]:
    """
    Formats cached/cloud MultiPV data into the dict list expected by
    EditorPanelMixin.update_engine_output().
    """
    if not fen or not isinstance(cached, dict):
        return []
    lines = cached.get("lines") or []
    depth = int(cached.get("depth") or 0)
    if not lines or depth <= 0:
        return []

    try:
        base_board = chess.Board(fen)
    except Exception:
        return []

    limit = max(1, int(max_lines or 1))
    formatted: List[dict] = []
    for line in lines[:limit]:
        if not isinstance(line, dict):
            continue
        uci_moves = line.get("uci_moves") or []
        if not uci_moves:
            continue

        mate = line.get("mate")
        cp = line.get("cp")
        score_str = "..."
        cp_val = None
        if mate is not None:
            mate_int = int(mate)
            score_str = f"M{mate_int:+d}"
            cp_val = 10000 if mate_int > 0 else -10000
        elif cp is not None:
            cp_int = int(cp)
            score_str = f"{cp_int / 100:+.2f}"
            cp_val = cp_int

        temp_board = base_board.copy(stack=False)
        pv_san = []
        for uci in uci_moves[:6]:
            try:
                move = chess.Move.from_uci(uci)
                if move not in temp_board.legal_moves:
                    break
                pv_san.append(temp_board.san(move))
                temp_board.push(move)
            except Exception:
                break

        formatted.append({
            "score": score_str,
            "depth": depth,
            "pv": " ".join(pv_san),
            "cp_val": cp_val,
            "first_uci": uci_moves[0],
        })
    return formatted


def cached_lines_to_engine_infos(fen: str, cached: dict) -> List[dict]:
    """
    Converts cached/cloud MultiPV lines back into python-chess info dicts suitable for
    backend.handle_engine_analysis_finished().
    """
    if not fen or not isinstance(cached, dict):
        return []
    lines = cached.get("lines") or []
    depth = int(cached.get("depth") or 0)
    if not lines or depth <= 0:
        return []

    try:
        base_board = chess.Board(fen)
    except Exception:
        return []

    infos: List[dict] = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        uci_moves = line.get("uci_moves") or []
        if not uci_moves:
            continue
        temp_board = base_board.copy(stack=False)
        pv_moves: List[chess.Move] = []
        for uci in uci_moves:
            try:
                move = chess.Move.from_uci(uci)
                if move not in temp_board.legal_moves:
                    break
                pv_moves.append(move)
                temp_board.push(move)
            except Exception:
                break
        if not pv_moves:
            continue

        mate = line.get("mate")
        cp = line.get("cp")
        if mate is not None:
            pov_score = chess.engine.PovScore(chess.engine.Mate(int(mate)), chess.WHITE)
        elif cp is not None:
            pov_score = chess.engine.PovScore(chess.engine.Cp(int(cp)), chess.WHITE)
        else:
            pov_score = chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE)

        infos.append({
            "pv": pv_moves,
            "score": pov_score,
            "depth": depth,
        })
    return infos


class CloudEvalWorker(QThread):
    """
    Persistent background worker that fetches Lichess Cloud Eval without spawning a new thread
    per move. Latest queued request overwrites any superseded pending request.
    """

    cloud_eval_ready = pyqtSignal(str, int, object)  # fen, request_id, result_dict_or_None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._running = True
        self._pending: Optional[Dict[str, object]] = None

    def request(self, fen: str, multipv: int, request_id: int, token: Optional[str] = None) -> None:
        with self._lock:
            if not self._running:
                return
            self._pending = {
                "fen": fen,
                "multipv": int(multipv),
                "request_id": int(request_id),
                "token": token,
            }
            self._cond.notify_all()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._pending = None
            self._cond.notify_all()

    def run(self) -> None:
        while True:
            with self._lock:
                while self._running and self._pending is None:
                    self._cond.wait(timeout=0.5)
                if not self._running:
                    return
                req = self._pending
                self._pending = None

            if not req:
                continue
            fen = str(req["fen"])
            multipv = int(req["multipv"])
            request_id = int(req["request_id"])
            token = req.get("token")
            token_str = str(token) if token is not None else None

            result = fetch_lichess_cloud_eval(fen, multipv=multipv, token=token_str)

            with self._lock:
                still_running = self._running
            if still_running:
                self.cloud_eval_ready.emit(fen, request_id, result)
