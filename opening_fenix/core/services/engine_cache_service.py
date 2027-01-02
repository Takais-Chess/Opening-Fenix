"""
Global persistent cache for chess engine evaluations (e.g. Stockfish depth 25).
Persists best-move findings across application restarts and repertoires.
"""

import datetime
import json
import os
import sqlite3
import threading
import weakref
from collections import OrderedDict
from typing import Optional, Dict, Iterable, Any
from opening_fenix.core.utils import get_user_dir

_lock = threading.Lock()
_initialized_db_paths: set = set()
_MAX_CACHE_ENTRIES = 25000
CLOUD_EVAL_MAX_AGE_DAYS = 365


def is_cloud_eval_expired(
    updated_at: Optional[str],
    max_age_days: int = CLOUD_EVAL_MAX_AGE_DAYS,
    now: Optional[datetime.datetime] = None,
) -> bool:
    """
    Returns True if a cached Lichess Cloud Eval timestamp is missing, unparseable,
    or at least max_age_days old (UTC).
    """
    if not updated_at or not isinstance(updated_at, str):
        return True
    raw = updated_at.strip()
    if not raw:
        return True
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        parsed = datetime.datetime.fromisoformat(iso)
    except ValueError:
        try:
            parsed = datetime.datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return True

    if parsed.tzinfo is None:
        parsed_utc = parsed.replace(tzinfo=datetime.timezone.utc)
    else:
        parsed_utc = parsed.astimezone(datetime.timezone.utc)

    if now is None:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
    elif now.tzinfo is None:
        now_utc = now.replace(tzinfo=datetime.timezone.utc)
    else:
        now_utc = now.astimezone(datetime.timezone.utc)

    return (now_utc - parsed_utc) >= datetime.timedelta(days=int(max_age_days))


def _clean_fen(fen: str) -> str:
    s = fen.strip()
    if s.count(" ") >= 5:
        return s.rsplit(" ", 2)[0]
    parts = s.split(" ")
    return " ".join(parts[:4])


def _lru_set(cache: OrderedDict, key: str, value: Any) -> None:
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > _MAX_CACHE_ENTRIES:
        cache.popitem(last=False)


def get_engine_cache_db_path(custom_dir: Optional[str] = None) -> str:
    """Returns the path to the global engine evaluation cache database."""
    base_dir = custom_dir or get_user_dir()
    cache_dir = os.path.join(base_dir, "cache")
    os.makedirs(cache_dir, exist_ok=True)
    return os.path.join(cache_dir, "engine_eval_cache.db")


class EngineCacheService:
    """
    Thread-safe service to store and query engine evaluations (depth, best move, and MultiPV scores).
    Uses a local SQLite database in the user cache directory with a bounded in-memory L1 LRU cache
    and persistent thread-local SQLite connections.
    """
    _instances: weakref.WeakSet = weakref.WeakSet()

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or get_engine_cache_db_path()
        self._local_cache: OrderedDict[str, tuple] = OrderedDict()
        self._alt_cache: OrderedDict[str, tuple] = OrderedDict()
        self._multipv_cache: OrderedDict[str, dict] = OrderedDict()
        self._tls = threading.local()
        self._open_connections: list = []
        self._gen = 0
        with _lock:
            EngineCacheService._instances.add(self)
        self._init_db()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._tls, "conn", None)
        conn_path = getattr(self._tls, "db_path", None)
        conn_gen = getattr(self._tls, "gen", -1)
        if conn is not None and conn_path == self.db_path and conn_gen == self._gen:
            return conn
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._tls.conn = None

        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA cache_size=-8000;")
        self._tls.conn = conn
        self._tls.db_path = self.db_path
        self._tls.gen = self._gen
        with _lock:
            self._open_connections.append(conn)
        return conn

    def close(self) -> None:
        """Closes all open thread-local SQLite connections for this cache instance."""
        self._tls.conn = None
        self._tls.db_path = None
        with _lock:
            self._gen += 1
            conns = list(self._open_connections)
            self._open_connections.clear()
            EngineCacheService._instances.discard(self)
        for c in conns:
            try:
                c.close()
            except Exception:
                pass

    @classmethod
    def close_all(cls) -> None:
        """Closes all active EngineCacheService connections across all instances."""
        with _lock:
            instances = list(cls._instances)
        for inst in instances:
            try:
                inst.close()
            except Exception:
                pass

    def _init_db(self):
        abs_path = os.path.abspath(self.db_path)
        with _lock:
            if abs_path in _initialized_db_paths and os.path.exists(self.db_path):
                return
            try:
                conn = sqlite3.connect(self.db_path, timeout=15.0)
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                with conn:
                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS engine_evals (
                            fen TEXT PRIMARY KEY,
                            depth INTEGER NOT NULL,
                            best_uci TEXT NOT NULL,
                            eval_json TEXT,
                            alternate_moves_json TEXT,
                            alternates_depth INTEGER,
                            alternates_exhaustive INTEGER DEFAULT 0,
                            multipv_lines_json TEXT,
                            multipv_depth INTEGER,
                            multipv_count INTEGER,
                            multipv_source TEXT,
                            multipv_knodes INTEGER,
                            multipv_engine TEXT,
                            multipv_updated_at TIMESTAMP,
                            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        );
                    """)
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_engine_evals_depth ON engine_evals (depth);")
                    try:
                        conn.execute("CREATE INDEX IF NOT EXISTS idx_engine_evals_alt_depth ON engine_evals (alternates_depth);")
                    except Exception:
                        pass
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(engine_evals)").fetchall()}
                    if "eval_json" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN eval_json TEXT;")
                    if "alternate_moves_json" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN alternate_moves_json TEXT;")
                    if "alternates_depth" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN alternates_depth INTEGER;")
                    if "alternates_exhaustive" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN alternates_exhaustive INTEGER DEFAULT 0;")
                    if "multipv_lines_json" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_lines_json TEXT;")
                    if "multipv_depth" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_depth INTEGER;")
                    if "multipv_count" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_count INTEGER;")
                    if "multipv_source" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_source TEXT;")
                    if "multipv_knodes" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_knodes INTEGER;")
                    if "multipv_engine" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_engine TEXT;")
                    if "multipv_updated_at" not in cols:
                        conn.execute("ALTER TABLE engine_evals ADD COLUMN multipv_updated_at TIMESTAMP;")
                conn.close()
                _initialized_db_paths.add(abs_path)
            except Exception:
                pass

    def get_best_move(self, fen: str, min_depth: int = 25) -> Optional[str]:
        """
        Retrieves the cached best move for a FEN if evaluated at >= min_depth.
        Returns the move in UCI string format, or None if not cached.
        """
        if not fen:
            return None
        clean = _clean_fen(fen)

        # 1. Fast in-memory check
        with _lock:
            if clean in self._local_cache:
                entry = self._local_cache[clean]
                cached_uci, cached_depth = entry[0], entry[1]
                if cached_depth >= min_depth:
                    return cached_uci

        # 2. SQLite lookup
        try:
            conn = self._get_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT best_uci, depth, eval_json FROM engine_evals WHERE fen = ? AND depth >= ?",
                (clean, min_depth)
            )
            row = cur.fetchone()
            cur.close()
            if row:
                best_uci, depth, eval_json = row[0], row[1], row[2]
                eval_data = None
                if eval_json:
                    try:
                        eval_data = json.loads(eval_json)
                    except Exception:
                        pass
                with _lock:
                    _lru_set(self._local_cache, clean, (best_uci, depth, eval_data))
                return best_uci
        except Exception:
            pass
        return None

    def get_eval_data(self, fen: str, min_depth: int = 25) -> Optional[dict]:
        """
        Retrieves cached evaluation data (best_uci, best_score, moves dict) for a FEN.
        Returns a dict with {"best_uci": str, "best_score": Optional[int], "moves": dict, "depth": int} or None.
        """
        if not fen:
            return None
        clean = _clean_fen(fen)

        with _lock:
            if clean in self._local_cache:
                entry = self._local_cache[clean]
                cached_uci, cached_depth = entry[0], entry[1]
                cached_eval = entry[2] if len(entry) > 2 else None
                if cached_depth >= min_depth:
                    if cached_eval and isinstance(cached_eval, dict):
                        return {**cached_eval, "best_uci": cached_uci, "depth": cached_depth}
                    return {
                        "best_uci": cached_uci,
                        "best_score": None,
                        "moves": {cached_uci: 0},
                        "depth": cached_depth,
                    }

        try:
            conn = self._get_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT best_uci, depth, eval_json FROM engine_evals WHERE fen = ? AND depth >= ?",
                (clean, min_depth)
            )
            row = cur.fetchone()
            cur.close()
            if row:
                best_uci, depth, eval_json = row[0], row[1], row[2]
                eval_data = None
                if eval_json:
                    try:
                        eval_data = json.loads(eval_json)
                    except Exception:
                        eval_data = None
                with _lock:
                    _lru_set(self._local_cache, clean, (best_uci, depth, eval_data))

                if eval_data and isinstance(eval_data, dict):
                    return {**eval_data, "best_uci": best_uci, "depth": depth}
                return {
                    "best_uci": best_uci,
                    "best_score": None,
                    "moves": {best_uci: 0},
                    "depth": depth,
                }
        except Exception:
            pass
        return None

    def get_batch(self, fens: Iterable[str], min_depth: int = 25) -> Dict[str, str]:
        """
        Retrieves cached best moves for multiple FENs at once.
        Returns a mapping of {clean_fen: best_uci}.
        """
        result = {}
        missing = []
        cleaned = list(dict.fromkeys(_clean_fen(f) for f in fens if f))
        with _lock:
            for c in cleaned:
                if c in self._local_cache:
                    entry = self._local_cache[c]
                    c_uci, c_depth = entry[0], entry[1]
                    if c_depth >= min_depth:
                        result[c] = c_uci
                    else:
                        missing.append(c)
                else:
                    missing.append(c)

        if not missing:
            return result

        try:
            conn = self._get_connection()
            cur = conn.cursor()
            fetched_entries = []
            for i in range(0, len(missing), 500):
                chunk = missing[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                query = f"SELECT fen, best_uci, depth, eval_json FROM engine_evals WHERE fen IN ({placeholders}) AND depth >= ?"
                cur.execute(query, (*chunk, min_depth))
                for r_fen, r_uci, r_depth, r_eval_json in cur.fetchall():
                    result[r_fen] = r_uci
                    eval_data = None
                    if r_eval_json:
                        try:
                            eval_data = json.loads(r_eval_json)
                        except Exception:
                            pass
                    fetched_entries.append((r_fen, (r_uci, r_depth, eval_data)))
            cur.close()
            if fetched_entries:
                with _lock:
                    for r_fen, entry in fetched_entries:
                        _lru_set(self._local_cache, r_fen, entry)
        except Exception:
            pass
        return result

    def get_eval_data_batch(self, fens: Iterable[str], min_depth: int = 25) -> Dict[str, dict]:
        """Batch-retrieves full eval_data dicts for multiple FENs."""
        result: Dict[str, dict] = {}
        missing = []
        cleaned = list(dict.fromkeys(_clean_fen(f) for f in fens if f))
        with _lock:
            for c in cleaned:
                if c in self._local_cache:
                    entry = self._local_cache[c]
                    c_uci, c_depth = entry[0], entry[1]
                    c_eval = entry[2] if len(entry) > 2 else None
                    if c_depth >= min_depth:
                        if c_eval and isinstance(c_eval, dict):
                            result[c] = {**c_eval, "best_uci": c_uci, "depth": c_depth}
                        else:
                            result[c] = {"best_uci": c_uci, "best_score": None, "moves": {c_uci: 0}, "depth": c_depth}
                        continue
                missing.append(c)

        if not missing:
            return result

        try:
            conn = self._get_connection()
            cur = conn.cursor()
            fetched_entries = []
            for i in range(0, len(missing), 500):
                chunk = missing[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                query = f"SELECT fen, best_uci, depth, eval_json FROM engine_evals WHERE fen IN ({placeholders}) AND depth >= ?"
                cur.execute(query, (*chunk, min_depth))
                for r_fen, r_uci, r_depth, r_eval_json in cur.fetchall():
                    eval_data = None
                    if r_eval_json:
                        try:
                            eval_data = json.loads(r_eval_json)
                        except Exception:
                            pass
                    fetched_entries.append((r_fen, (r_uci, r_depth, eval_data)))
                    if eval_data and isinstance(eval_data, dict):
                        result[r_fen] = {**eval_data, "best_uci": r_uci, "depth": r_depth}
                    else:
                        result[r_fen] = {"best_uci": r_uci, "best_score": None, "moves": {r_uci: 0}, "depth": r_depth}
            cur.close()
            if fetched_entries:
                with _lock:
                    for r_fen, entry in fetched_entries:
                        _lru_set(self._local_cache, r_fen, entry)
        except Exception:
            pass
        return result

    def get_alternate_moves_batch(self, fens: Iterable[str], min_depth: int = 18, require_exhaustive: bool = True) -> Dict[str, dict]:
        """Batch-retrieves cached alternate moves for multiple FENs."""
        result: Dict[str, dict] = {}
        missing = []
        cleaned = list(dict.fromkeys(_clean_fen(f) for f in fens if f))
        with _lock:
            for c in cleaned:
                if c in self._alt_cache:
                    gm, d, exh, b_uci = self._alt_cache[c]
                    if d >= min_depth and (exh or not require_exhaustive):
                        result[c] = {"good_moves": list(gm), "depth": d, "is_exhaustive": exh, "best_uci": b_uci}
                        continue
                missing.append(c)

        if not missing:
            return result

        try:
            conn = self._get_connection()
            cur = conn.cursor()
            fetched = []
            for i in range(0, len(missing), 500):
                chunk = missing[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                query = (
                    f"SELECT fen, alternate_moves_json, alternates_depth, alternates_exhaustive, best_uci "
                    f"FROM engine_evals WHERE fen IN ({placeholders}) AND alternates_depth >= ?"
                )
                cur.execute(query, (*chunk, min_depth))
                for r_fen, alt_json, depth, is_exh_raw, best_uci in cur.fetchall():
                    if not alt_json:
                        continue
                    is_exh = bool(is_exh_raw)
                    if require_exhaustive and not is_exh:
                        continue
                    try:
                        moves = json.loads(alt_json)
                        if isinstance(moves, list):
                            fetched.append((r_fen, (moves, depth, is_exh, best_uci)))
                            result[r_fen] = {
                                "good_moves": list(moves),
                                "depth": depth,
                                "is_exhaustive": is_exh,
                                "best_uci": best_uci,
                            }
                    except Exception:
                        pass
            cur.close()
            if fetched:
                with _lock:
                    for r_fen, entry in fetched:
                        _lru_set(self._alt_cache, r_fen, entry)
        except Exception:
            pass
        return result

    def set_best_move(self, fen: str, depth: int, best_uci: str):
        """
        Stores or updates an engine evaluation for a FEN.
        Only overwrites if the new evaluation has equal or higher depth.
        """
        self.set_eval_data(fen, depth, best_uci, None)

    def set_eval_data(self, fen: str, depth: int, best_uci: str, eval_data: Optional[dict] = None):
        """
        Stores or updates an engine evaluation with full MultiPV candidate move scores.
        Only overwrites if the new evaluation has equal or higher depth.
        When updating at the same depth, merges candidate `moves` dicts so single-PV
        writes never wipe previously cached MultiPV move scores.
        """
        if not fen or not best_uci:
            return
        clean = _clean_fen(fen)
        merged_eval = dict(eval_data) if isinstance(eval_data, dict) else None

        existing_depth = None
        existing_eval = None
        with _lock:
            cached_entry = self._local_cache.get(clean)
            if cached_entry is not None:
                existing_depth = cached_entry[1]
                existing_eval = cached_entry[2] if len(cached_entry) > 2 else None
                if existing_depth is not None and existing_depth > depth:
                    return

        if existing_depth is None:
            try:
                conn = self._get_connection()
                row = conn.execute(
                    "SELECT depth, eval_json FROM engine_evals WHERE fen = ?",
                    (clean,),
                ).fetchone()
                if row is not None:
                    existing_depth = row[0]
                    if existing_depth is not None and existing_depth > depth:
                        return
                    if row[1]:
                        try:
                            parsed = json.loads(row[1])
                            if isinstance(parsed, dict):
                                existing_eval = parsed
                        except Exception:
                            existing_eval = None
            except Exception:
                pass

        if existing_depth == depth and isinstance(existing_eval, dict):
            if merged_eval is None:
                merged_eval = dict(existing_eval)
            else:
                ex_moves = existing_eval.get("moves")
                new_moves = merged_eval.get("moves")
                if isinstance(ex_moves, dict) and isinstance(new_moves, dict):
                    merged_eval["moves"] = {**ex_moves, **new_moves}
                elif isinstance(ex_moves, dict) and not new_moves:
                    merged_eval["moves"] = dict(ex_moves)
                if merged_eval.get("best_score") is None and existing_eval.get("best_score") is not None:
                    merged_eval["best_score"] = existing_eval["best_score"]

        eval_json_str = None
        if merged_eval and isinstance(merged_eval, dict):
            try:
                eval_json_str = json.dumps(merged_eval)
            except Exception:
                eval_json_str = None

        with _lock:
            cached_entry = self._local_cache.get(clean)
            if cached_entry is not None and cached_entry[1] is not None and cached_entry[1] > depth:
                return
            _lru_set(self._local_cache, clean, (best_uci, depth, merged_eval))

        try:
            conn = self._get_connection()
            with conn:
                conn.execute("""
                    INSERT INTO engine_evals (fen, depth, best_uci, eval_json, updated_at)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(fen) DO UPDATE SET
                        depth = excluded.depth,
                        best_uci = excluded.best_uci,
                        eval_json = COALESCE(excluded.eval_json, engine_evals.eval_json),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE excluded.depth >= engine_evals.depth;
                """, (clean, depth, best_uci, eval_json_str))
        except Exception:
            pass

    def get_alternate_moves(self, fen: str, min_depth: int = 18, require_exhaustive: bool = True) -> Optional[dict]:
        """
        Retrieves cached alternate moves for a FEN.
        Returns a dict {"good_moves": list, "depth": int, "is_exhaustive": bool, "best_uci": Optional[str]} or None.
        If require_exhaustive is True, returns data only if is_exhaustive is True and depth >= min_depth.
        """
        if not fen:
            return None
        clean = _clean_fen(fen)

        with _lock:
            if clean in self._alt_cache:
                gm, d, exh, b_uci = self._alt_cache[clean]
                if d >= min_depth and (exh or not require_exhaustive):
                    return {"good_moves": list(gm), "depth": d, "is_exhaustive": exh, "best_uci": b_uci}

        try:
            conn = self._get_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT alternate_moves_json, alternates_depth, alternates_exhaustive, best_uci "
                "FROM engine_evals WHERE fen = ? AND alternates_depth >= ?",
                (clean, min_depth)
            )
            row = cur.fetchone()
            cur.close()
            if row and row[0]:
                alt_json, depth, is_exh, best_uci = row[0], row[1], bool(row[2]), row[3]
                if require_exhaustive and not is_exh:
                    return None
                try:
                    moves = json.loads(alt_json)
                    if isinstance(moves, list):
                        with _lock:
                            _lru_set(self._alt_cache, clean, (moves, depth, is_exh, best_uci))
                        return {
                            "good_moves": list(moves),
                            "depth": depth,
                            "is_exhaustive": is_exh,
                            "best_uci": best_uci
                        }
                except Exception:
                    pass
        except Exception:
            pass
        return None

    def set_alternate_moves(
        self,
        fen: str,
        depth: int,
        good_moves: list,
        is_exhaustive: bool = True,
        best_uci: Optional[str] = None
    ):
        """
        Stores or updates alternate moves evaluation for a FEN.
        Only overwrites existing good_moves if:
          1. New evaluation is exhaustive and previous was not, OR
          2. New evaluation has >= depth and is at least as exhaustive as previous, OR
          3. Previous had no alternate moves.
        If the new evaluation is NOT exhaustive, it merges good_moves with existing cached good_moves.
        Preserves existing targeted/transposition eval_json and best_uci.
        """
        if not fen or good_moves is None:
            return
        clean = _clean_fen(fen)
        cleaned_moves = list(dict.fromkeys(good_moves))
        alt_json_str = json.dumps(cleaned_moves)
        is_exh_int = 1 if is_exhaustive else 0

        try:
            conn = self._get_connection()
            with conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT alternate_moves_json, alternates_depth, alternates_exhaustive, best_uci FROM engine_evals WHERE fen = ?",
                    (clean,)
                )
                row = cur.fetchone()
                if row:
                    prev_json, prev_depth, prev_exh, prev_best = row[0], row[1] or 0, bool(row[2]), row[3]
                    eff_best = best_uci or prev_best or (cleaned_moves[0] if cleaned_moves else "")
                    
                    merged_moves = cleaned_moves
                    if prev_json:
                        try:
                            prev_list = json.loads(prev_json)
                            if isinstance(prev_list, list):
                                if not is_exhaustive or not prev_exh or depth < prev_depth:
                                    merged_moves = list(dict.fromkeys(prev_list + cleaned_moves))
                                else:
                                    merged_moves = cleaned_moves
                                alt_json_str = json.dumps(merged_moves)
                        except Exception:
                            pass

                    should_update = False
                    if prev_json is None:
                        should_update = True
                    elif is_exhaustive and not prev_exh:
                        should_update = True
                    elif is_exhaustive == prev_exh and depth >= prev_depth:
                        should_update = True
                    elif not is_exhaustive:
                        should_update = True

                    new_exh = True if (is_exhaustive or prev_exh) else False
                    new_depth = max(depth, prev_depth)

                    if should_update:
                        cur.execute("""
                            UPDATE engine_evals SET
                                alternate_moves_json = ?,
                                alternates_depth = ?,
                                alternates_exhaustive = ?,
                                best_uci = CASE WHEN best_uci IS NOT NULL AND best_uci != '' THEN best_uci ELSE ? END,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE fen = ?
                        """, (alt_json_str, new_depth, 1 if new_exh else 0, eff_best, clean))

                    with _lock:
                        _lru_set(self._alt_cache, clean, (merged_moves, new_depth, new_exh, eff_best))
                else:
                    eff_best = best_uci or (cleaned_moves[0] if cleaned_moves else "")
                    cur.execute("""
                        INSERT INTO engine_evals (fen, depth, best_uci, alternate_moves_json, alternates_depth, alternates_exhaustive, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """, (clean, depth, eff_best, alt_json_str, depth, is_exh_int))
                    with _lock:
                        _lru_set(self._alt_cache, clean, (cleaned_moves, depth, is_exhaustive, eff_best))
                cur.close()
        except Exception:
            pass

    def clear_alternate_moves(self):
        """
        Clears alternate moves analysis data from the cache table.
        Leaves best_uci and transposition eval_json intact.
        """
        with _lock:
            self._alt_cache.clear()
        try:
            conn = self._get_connection()
            with conn:
                conn.execute("""
                    UPDATE engine_evals SET
                        alternate_moves_json = NULL,
                        alternates_depth = NULL,
                        alternates_exhaustive = 0
                """)
        except Exception:
            pass

    def get_multipv(self, fen: str) -> Optional[dict]:
        """
        Retrieves cached full MultiPV lines for a FEN.
        Returns {"depth": int, "lines": list[dict], "multipv_count": int, "source": str, "knodes": Optional[int]}
        or None if not cached.
        """
        if not fen:
            return None
        clean = _clean_fen(fen)

        with _lock:
            if clean in self._multipv_cache:
                entry = self._multipv_cache[clean]
                self._multipv_cache.move_to_end(clean)
                return {
                    "depth": entry["depth"],
                    "lines": [dict(line, uci_moves=list(line.get("uci_moves", []))) for line in entry["lines"]],
                    "multipv_count": entry["multipv_count"],
                    "source": entry["source"],
                    "knodes": entry.get("knodes"),
                    "engine": entry.get("engine"),
                    "updated_at": entry.get("updated_at"),
                }

        try:
            conn = self._get_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT multipv_lines_json, multipv_depth, multipv_count, multipv_source, multipv_knodes, "
                "multipv_engine, COALESCE(multipv_updated_at, updated_at) "
                "FROM engine_evals WHERE fen = ? AND multipv_lines_json IS NOT NULL",
                (clean,),
            )
            row = cur.fetchone()
            cur.close()
            if row and row[0]:
                lines_json, depth, count, source, knodes, engine_name, updated_at = (
                    row[0], row[1] or 0, row[2] or 0, row[3] or "local", row[4], row[5], row[6]
                )
                lines = json.loads(lines_json)
                if isinstance(lines, list) and lines and depth > 0:
                    entry = {
                        "depth": int(depth),
                        "lines": lines,
                        "multipv_count": int(count) if count else len(lines),
                        "source": str(source),
                        "knodes": int(knodes) if knodes is not None else None,
                        "engine": str(engine_name) if engine_name else None,
                        "updated_at": str(updated_at) if updated_at else None,
                    }
                    with _lock:
                        _lru_set(self._multipv_cache, clean, entry)
                    return {
                        "depth": entry["depth"],
                        "lines": [dict(line, uci_moves=list(line.get("uci_moves", []))) for line in entry["lines"]],
                        "multipv_count": entry["multipv_count"],
                        "source": entry["source"],
                        "knodes": entry.get("knodes"),
                        "engine": entry.get("engine"),
                        "updated_at": entry.get("updated_at"),
                    }
        except Exception:
            pass
        return None

    def set_multipv(
        self,
        fen: str,
        depth: int,
        lines: list,
        source: str = "local",
        knodes: Optional[int] = None,
        engine_id: Optional[str] = None,
    ) -> bool:
        """
        Stores or updates full MultiPV lines for a FEN without downgrading PV coverage.
        Allows overwriting expired Lichess Cloud Eval entries or stale local entries
        from a different engine identifier even at a lower/equal depth.
        Returns True if stored/updated, False if skipped.
        """
        if not fen or not depth or int(depth) <= 0 or not isinstance(lines, list) or not lines:
            return False
        depth = int(depth)
        valid_lines = []
        for line in lines:
            if not isinstance(line, dict):
                continue
            raw_moves = line.get("uci_moves")
            if not isinstance(raw_moves, list) or not raw_moves:
                continue
            clean_moves = [str(m).strip() for m in raw_moves if m and str(m).strip()]
            if not clean_moves:
                continue
            valid_lines.append({
                "uci_moves": clean_moves,
                "cp": int(line["cp"]) if line.get("cp") is not None else None,
                "mate": int(line["mate"]) if line.get("mate") is not None else None,
            })
        if not valid_lines:
            return False

        clean = _clean_fen(fen)
        new_count = len(valid_lines)
        best_uci = valid_lines[0]["uci_moves"][0]
        src = str(source or "local")
        knodes_val = int(knodes) if knodes is not None else None
        engine_val = engine_id.strip() if isinstance(engine_id, str) and engine_id.strip() else None
        now_ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        lines_json = json.dumps(valid_lines)

        try:
            conn = self._get_connection()
            with conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT multipv_depth, multipv_count, multipv_source, depth, best_uci, multipv_lines_json, "
                    "multipv_engine, COALESCE(multipv_updated_at, updated_at) "
                    "FROM engine_evals WHERE fen = ?",
                    (clean,),
                )
                row = cur.fetchone()
                should_write_mpv = False
                updated_single_pv = False
                prev_is_stale = False
                if row:
                    prev_mpv_depth = int(row[0] or 0)
                    prev_mpv_count = int(row[1] or 0)
                    prev_mpv_source = str(row[2] or "local")
                    prev_depth = int(row[3] or 0)
                    prev_best = row[4] or ""
                    has_prev_mpv = bool(row[5]) and prev_mpv_depth > 0
                    prev_mpv_engine = str(row[6]).strip() if row[6] else None
                    prev_mpv_updated_at = str(row[7]) if row[7] else None

                    if has_prev_mpv:
                        if prev_mpv_source == "lichess_cloud" and is_cloud_eval_expired(prev_mpv_updated_at):
                            prev_is_stale = True
                        elif (
                            src == "local"
                            and prev_mpv_source == "local"
                            and engine_val is not None
                            and prev_mpv_engine != engine_val
                        ):
                            prev_is_stale = True

                    if not has_prev_mpv or prev_is_stale:
                        should_write_mpv = True
                    elif new_count >= prev_mpv_count and depth > prev_mpv_depth:
                        should_write_mpv = True
                    elif new_count > prev_mpv_count and depth == prev_mpv_depth:
                        should_write_mpv = True
                    elif new_count >= 3 and depth > prev_mpv_depth:
                        should_write_mpv = True

                    if should_write_mpv:
                        eff_depth = depth if prev_is_stale else max(prev_depth, depth)
                        eff_best = best_uci if (prev_is_stale or depth >= prev_depth or not prev_best) else prev_best
                        cur.execute(
                            """
                            UPDATE engine_evals SET
                                depth = ?,
                                best_uci = ?,
                                multipv_lines_json = ?,
                                multipv_depth = ?,
                                multipv_count = ?,
                                multipv_source = ?,
                                multipv_knodes = ?,
                                multipv_engine = ?,
                                multipv_updated_at = ?,
                                updated_at = ?
                            WHERE fen = ?
                            """,
                            (
                                eff_depth,
                                eff_best,
                                lines_json,
                                depth,
                                new_count,
                                src,
                                knodes_val,
                                engine_val,
                                now_ts,
                                now_ts,
                                clean,
                            ),
                        )
                        updated_single_pv = eff_depth != prev_depth or eff_best != prev_best
                    elif depth > prev_depth or (depth == prev_depth and not prev_best):
                        cur.execute(
                            """
                            UPDATE engine_evals SET
                                depth = ?,
                                best_uci = ?,
                                updated_at = ?
                            WHERE fen = ?
                            """,
                            (max(prev_depth, depth), best_uci, now_ts, clean),
                        )
                        updated_single_pv = True
                else:
                    should_write_mpv = True
                    updated_single_pv = True
                    cur.execute(
                        """
                        INSERT INTO engine_evals (
                            fen, depth, best_uci,
                            multipv_lines_json, multipv_depth, multipv_count, multipv_source, multipv_knodes,
                            multipv_engine, multipv_updated_at,
                            updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean,
                            depth,
                            best_uci,
                            lines_json,
                            depth,
                            new_count,
                            src,
                            knodes_val,
                            engine_val,
                            now_ts,
                            now_ts,
                        ),
                    )
                cur.close()

            if should_write_mpv or updated_single_pv:
                with _lock:
                    if updated_single_pv:
                        self._local_cache.pop(clean, None)
                    if should_write_mpv:
                        entry = {
                            "depth": depth,
                            "lines": valid_lines,
                            "multipv_count": new_count,
                            "source": src,
                            "knodes": knodes_val,
                            "engine": engine_val,
                            "updated_at": now_ts,
                        }
                        _lru_set(self._multipv_cache, clean, entry)
            return should_write_mpv
        except Exception:
            return False

    def clear_multipv_cache(self) -> None:
        """
        Clears cached MultiPV lines from the cache table.
        Leaves best_uci, eval_json, and alternate_moves intact.
        """
        with _lock:
            self._multipv_cache.clear()
        try:
            conn = self._get_connection()
            with conn:
                conn.execute("""
                    UPDATE engine_evals SET
                        multipv_lines_json = NULL,
                        multipv_depth = NULL,
                        multipv_count = NULL,
                        multipv_source = NULL,
                        multipv_knodes = NULL,
                        multipv_engine = NULL,
                        multipv_updated_at = NULL
                """)
        except Exception:
            pass

    def get_cache_stats(self) -> dict:
        """Returns summary statistics for the engine evaluation cache database."""
        total_positions = 0
        multipv_positions = 0
        size_bytes = 0
        try:
            if os.path.exists(self.db_path):
                size_bytes = os.path.getsize(self.db_path)
            conn = self._get_connection()
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*), COUNT(multipv_lines_json) FROM engine_evals")
            row = cur.fetchone()
            cur.close()
            if row:
                total_positions = int(row[0] or 0)
                multipv_positions = int(row[1] or 0)
        except Exception:
            pass
        return {
            "total_positions": total_positions,
            "multipv_positions": multipv_positions,
            "size_bytes": size_bytes,
        }


