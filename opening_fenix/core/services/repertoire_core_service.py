import os
import sqlite3
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import List, Dict, Any, Optional, Tuple, Set
from opening_fenix.core.db.models import RepertoireLevel, Base, Move, RepertoireMove, Position, LichessData, Metadata
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.meta_utils import get_meta, set_meta, delete_repertoire_db
from opening_fenix.core.utils import (
    get_repertoire_dir,
    get_repertoire_db_path,
    get_user_dir,
    initialize_repertoire_assets,
)
from opening_fenix.core.services.analysis_service import get_repertoire_analysis_status
from opening_fenix.core.services.local_ui_cache import (
    connect_sqlite_readonly,
    get_local_ui_cache_section,
    set_local_ui_cache_section,
    invalidate_local_ui_cache,
)
from opening_fenix.core.services.profile_service import update_repertoire_name_globally
from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui
import json

def fetch_repertoire_levels(session: Session) -> List[Dict[str, Any]]:
    """Standalone function to fetch repertoire levels using a provided session."""
    if not session: return []
    lvls = session.query(RepertoireLevel).order_by(RepertoireLevel.order).all()
    return [{"id": l.id, "name": l.name, "order": l.order, "target_elo": l.target_elo} for l in lvls]

MIN_MULTI_ELO_COVERAGE_RATIO = 0.10

_levels_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, int], List[Dict[str, Any]]]] = {}
_meta_fast_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, int], Dict[str, str]]] = {}
_lichess_elos_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, int], Tuple[Optional[str], List[str]]]] = {}
_elo_coverages_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, int], Dict[str, float]]] = {}
_cached_all_repos: Optional[List[str]] = None
_cached_all_repos_mtime: Optional[tuple] = None
_UNSET = object()

def _get_db_file_sig(abs_db_path: str) -> Tuple[int, int, int, int]:
    """Returns (db_mtime_ns, db_size, wal_mtime_ns, wal_size) so cached DB metadata self-invalidates on external writes."""
    try:
        st = os.stat(abs_db_path)
        db_mtime, db_size = st.st_mtime_ns, st.st_size
    except OSError:
        return (0, 0, 0, 0)
    try:
        wst = os.stat(abs_db_path + "-wal")
        wal_mtime, wal_size = wst.st_mtime_ns, wst.st_size
    except OSError:
        wal_mtime, wal_size = 0, 0
    return (db_mtime, db_size, wal_mtime, wal_size)

def invalidate_all_repertoires_cache() -> None:
    """Invalidates the in-memory cache of all valid repertoire names."""
    global _cached_all_repos, _cached_all_repos_mtime
    _cached_all_repos = None
    _cached_all_repos_mtime = None


_FORBIDDEN_REPERTOIRE_CHARS = set('\\/:*?"<>|')


def create_empty_repertoire(repo_name: str, color: str = "w") -> str:
    """Create and initialize a new empty repertoire with default levels and color metadata."""
    clean_name = (repo_name or "").strip()
    if (
        not clean_name
        or clean_name in (".", "..")
        or clean_name.lower() == "test"
        or any(c in _FORBIDDEN_REPERTOIRE_CHARS for c in clean_name)
    ):
        raise ValueError("Invalid repertoire name")

    db_path = get_repertoire_db_path(clean_name)
    if os.path.exists(db_path):
        raise FileExistsError(clean_name)

    repo_base = os.path.join(get_user_dir(), "repertoires")
    if os.path.exists(repo_base):
        existing_dirs = []
        try:
            with os.scandir(repo_base) as it:
                existing_dirs = [entry.name for entry in it if entry.is_dir()]
        except OSError:
            existing_dirs = []
        for dir_name in existing_dirs:
            if dir_name.lower() == clean_name.lower():
                raise FileExistsError(clean_name)

    norm_color = "b" if str(color).strip().lower() == "b" else "w"
    repo_dir = get_repertoire_dir(clean_name)
    initialize_repertoire_assets(repo_dir)

    db = DatabaseManager(db_path, base=Base)
    session = db.get_session()
    try:
        if session.query(RepertoireLevel).count() == 0:
            defaults = [
                tr_ui("repo_settings.level_default_1", "Grundlagen"),
                tr_ui("repo_settings.level_default_2", "Tiefe Theorie"),
                tr_ui("repo_settings.level_default_3", "Nachschlagewerk und Erklärungen"),
            ]
            for i, level_name in enumerate(defaults, 1):
                session.add(RepertoireLevel(name=level_name, order=i, target_elo=1500))
        set_meta(session, "color", norm_color)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        db.close()

    invalidate_all_repertoires_cache()
    invalidate_repertoire_levels_cache(clean_name, clear_comment_languages=True)
    return clean_name

_comment_languages_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, int], List[str]]] = {}
_comment_language_stats_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, int, int], Dict[str, Any]]] = {}
_COMMENT_LANGS_CACHE_VER = "3"

def _empty_comment_lang_stats() -> Dict[str, Any]:
    return {"overall": {"total": 0, "langs": {}}, "by_level": {}}

def invalidate_repertoire_comment_languages_cache(repo_name: Optional[str] = None) -> None:
    """Clears cached comment languages and stats for a specific repertoire or all repertoires."""
    for cache_dict in (_comment_languages_cache, _comment_language_stats_cache):
        if repo_name:
            for k in [k for k in cache_dict if (k[0] == repo_name if isinstance(k, tuple) else k == repo_name)]:
                cache_dict.pop(k, None)
        else:
            cache_dict.clear()
    invalidate_local_ui_cache(repo_name=repo_name)

def clear_repertoire_comment_languages_meta(session: Optional[Session], repo_name: Optional[str] = None) -> None:
    """Clears persisted and in-memory cached comment languages and stats for a repertoire."""
    if session is not None:
        try:
            from opening_fenix.core.db.models import Metadata
            session.query(Metadata).filter(
                Metadata.key.in_([
                    "available_comment_languages",
                    "available_comment_language_stats",
                    "available_comment_languages_ver",
                ])
            ).delete(synchronize_session=False)
        except Exception as e:
            logger.warning(f"Failed clearing available_comment_languages metadata: {e}")
    invalidate_repertoire_comment_languages_cache(repo_name)

def invalidate_repertoire_meta_cache(repo_name: Optional[str] = None) -> None:
    """Clears cached fast metadata for a specific repertoire or all repertoires."""
    for cache_dict in (_meta_fast_cache, _lichess_elos_cache, _elo_coverages_cache):
        if repo_name:
            for k in [k for k in cache_dict if (k[0] == repo_name if isinstance(k, tuple) else k == repo_name)]:
                cache_dict.pop(k, None)
        else:
            cache_dict.clear()

def invalidate_repertoire_levels_cache(repo_name: Optional[str] = None, clear_comment_languages: bool = False) -> None:
    """Clears cached levels for a specific repertoire or all repertoires."""
    if repo_name:
        for k in [k for k in _levels_cache if (k[0] == repo_name if isinstance(k, tuple) else k == repo_name)]:
            _levels_cache.pop(k, None)
        invalidate_repertoire_meta_cache(repo_name)
    else:
        _levels_cache.clear()
        _meta_fast_cache.clear()
    if clear_comment_languages:
        invalidate_repertoire_comment_languages_cache(repo_name)

def _parse_cached_comment_lang_meta(meta_map: Dict[str, str]) -> Optional[Tuple[List[str], Dict[str, Any]]]:
    if meta_map.get("available_comment_languages_ver") != _COMMENT_LANGS_CACHE_VER:
        return None
    raw_langs = meta_map.get("available_comment_languages")
    raw_stats = meta_map.get("available_comment_language_stats")
    if not raw_langs or not raw_stats:
        return None
    try:
        langs = json.loads(raw_langs)
        stats = json.loads(raw_stats)
        if isinstance(langs, list) and isinstance(stats, dict) and isinstance(stats.get("overall"), dict):
            return sorted(set(str(l).lower() for l in langs if l)), stats
    except Exception:
        pass
    return None


def _compute_comment_language_data(conn) -> Tuple[List[str], Dict[str, Any]]:
    from opening_fenix.core.utils import get_multilingual_comment_dict, has_meaningful_comment

    c = conn.cursor()
    c.execute(
        "SELECT key, value FROM metadata WHERE key IN "
        "('available_comment_languages', 'available_comment_language_stats', 'available_comment_languages_ver')"
    )
    meta_map = dict(c.fetchall())
    cached_meta = _parse_cached_comment_lang_meta(meta_map)
    if cached_meta is not None:
        return cached_meta

    c.execute("SELECT value FROM metadata WHERE key = 'comment_language'")
    meta_row = c.fetchone()
    repo_def_lang = meta_row[0].lower() if meta_row and meta_row[0] and meta_row[0] != "auto" else "de"

    c.execute("SELECT id, comment FROM positions WHERE comment IS NOT NULL AND comment != ''")
    comments = c.fetchall()

    parsed_positions: List[Tuple[int, Tuple[str, ...]]] = []
    overall_counts: Dict[str, int] = {}
    overall_total = 0

    for pos_id, raw_c in comments:
        if not raw_c or not raw_c.strip():
            continue
        c_dict = get_multilingual_comment_dict(raw_c, default_lang=repo_def_lang)
        pos_langs = tuple(sorted({lang.lower() for lang, val in c_dict.items() if lang and has_meaningful_comment(val)}))
        if not pos_langs:
            continue
        overall_total += 1
        for lang in pos_langs:
            overall_counts[lang] = overall_counts.get(lang, 0) + 1
        parsed_positions.append((pos_id, pos_langs))

    sorted_langs = sorted(overall_counts.keys())
    real_langs = [l for l in sorted_langs if l not in ("auto", "all")]

    by_level: Dict[str, Dict[str, Any]] = {}
    if len(real_langs) > 1:
        level_orders: Set[int] = set()
        try:
            c.execute('SELECT "order" FROM repertoire_levels ORDER BY "order"')
            for (l_ord,) in c.fetchall():
                if l_ord is not None:
                    level_orders.add(int(l_ord))
        except Exception:
            pass

        pos_min_level: Dict[int, int] = {}
        try:
            c.execute(
                "SELECT m.from_position_id, m.to_position_id, rm.level "
                "FROM repertoire_moves rm "
                "JOIN moves m ON m.id = rm.move_id "
                "WHERE rm.is_active = 1"
            )
            for f_id, t_id, lvl in c.fetchall():
                if lvl is None:
                    continue
                lvl_int = int(lvl)
                level_orders.add(lvl_int)
                for pid in (t_id, f_id):
                    if pid is None:
                        continue
                    prev = pos_min_level.get(pid)
                    if prev is None or lvl_int < prev:
                        pos_min_level[pid] = lvl_int
        except Exception:
            pass

        if level_orders and pos_min_level:
            per_lvl_total: Dict[int, int] = {}
            per_lvl_langs: Dict[int, Dict[str, int]] = {}
            for pos_id, pos_langs in parsed_positions:
                lvl_int = pos_min_level.get(pos_id)
                if lvl_int is None:
                    continue
                per_lvl_total[lvl_int] = per_lvl_total.get(lvl_int, 0) + 1
                lang_bucket = per_lvl_langs.setdefault(lvl_int, {})
                for lang in pos_langs:
                    lang_bucket[lang] = lang_bucket.get(lang, 0) + 1

            cum_total = 0
            cum_langs: Dict[str, int] = {}
            for l_ord in sorted(level_orders):
                cum_total += per_lvl_total.get(l_ord, 0)
                for lang, cnt in per_lvl_langs.get(l_ord, {}).items():
                    cum_langs[lang] = cum_langs.get(lang, 0) + cnt
                by_level[str(l_ord)] = {"total": cum_total, "langs": dict(cum_langs)}

    stats: Dict[str, Any] = {
        "overall": {"total": overall_total, "langs": overall_counts},
        "by_level": by_level,
    }

    return sorted_langs, stats


def _load_local_comment_lang_cache(
    abs_db_path: str,
    sig: Tuple[int, int, int, int],
) -> Optional[Tuple[List[str], Dict[str, Any]]]:
    cached = get_local_ui_cache_section(abs_db_path, sig, "comment_langs")
    if (
        isinstance(cached, dict)
        and cached.get("ver") == _COMMENT_LANGS_CACHE_VER
        and isinstance(cached.get("langs"), list)
        and isinstance(cached.get("stats"), dict)
    ):
        return list(cached["langs"]), cached["stats"]
    return None


def _save_local_comment_lang_cache(
    abs_db_path: str,
    sig: Tuple[int, int, int, int],
    langs: List[str],
    stats: Dict[str, Any],
) -> None:
    set_local_ui_cache_section(
        abs_db_path,
        sig,
        "comment_langs",
        {"ver": _COMMENT_LANGS_CACHE_VER, "langs": list(langs), "stats": stats},
    )


def _fetch_repertoire_comment_language_data_fast(
    repo_name: str,
    db_path: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    if not repo_name:
        return [], _empty_comment_lang_stats()

    if not db_path:
        db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return [], _empty_comment_lang_stats()

    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_langs = _comment_languages_cache.get(cache_key)
    cached_stats = _comment_language_stats_cache.get(cache_key)
    if (
        cached_langs is not None and cached_langs[0] == sig
        and cached_stats is not None and cached_stats[0] == sig
    ):
        return list(cached_langs[1]), cached_stats[1]

    local_hit = _load_local_comment_lang_cache(abs_db_path, sig)
    if local_hit is not None:
        langs, stats = local_hit
        _comment_languages_cache[cache_key] = (sig, list(langs))
        _comment_language_stats_cache[cache_key] = (sig, stats)
        return list(langs), stats

    res = None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        try:
            res = _compute_comment_language_data(conn)
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Fast comment languages fetch failed for {repo_name}: {e}")
        return [], _empty_comment_lang_stats()

    if res is not None:
        langs, stats = res
        post_sig = _get_db_file_sig(abs_db_path)
        _comment_languages_cache[cache_key] = (post_sig, list(langs))
        _comment_language_stats_cache[cache_key] = (post_sig, stats)
        _save_local_comment_lang_cache(abs_db_path, post_sig, langs, stats)
        return list(langs), stats
    return [], _empty_comment_lang_stats()


def get_repertoire_comment_languages_fast(repo_name: str) -> List[str]:
    """
    Fast, lightweight fetch of available comment languages in a repertoire (e.g. ['de', 'en']).
    Uses an in-memory cache, falls back to repertoire metadata 'available_comment_languages',
    and if missing, performs a lightweight SQLite scan once and caches the result into metadata.
    """
    if not repo_name:
        return []
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return []
    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_entry = _comment_languages_cache.get(cache_key)
    if cached_entry is not None and cached_entry[0] == sig:
        return list(cached_entry[1])
    langs, _ = _fetch_repertoire_comment_language_data_fast(repo_name)
    return langs


def get_repertoire_comment_language_stats_fast(repo_name: str) -> Dict[str, Any]:
    """
    Fast, lightweight fetch of per-level and overall comment language counts for a repertoire.
    """
    if not repo_name:
        return _empty_comment_lang_stats()
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return _empty_comment_lang_stats()
    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_entry = _comment_language_stats_cache.get(cache_key)
    if cached_entry is not None and cached_entry[0] == sig:
        return cached_entry[1]
    _, stats = _fetch_repertoire_comment_language_data_fast(repo_name)
    return stats


def get_cached_repertoire_comment_language_stats(repo_name: str) -> Optional[Dict[str, Any]]:
    """Pure in-memory lookup of cached comment language stats (0 SQLite I/O)."""
    if not repo_name:
        return None
    db_path = get_repertoire_db_path(repo_name)
    if not db_path or not os.path.exists(db_path):
        return None
    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    cached_entry = _comment_language_stats_cache.get(cache_key)
    if cached_entry is None:
        return None
    if cached_entry[0] != _get_db_file_sig(abs_db_path):
        return None
    return cached_entry[1]

def get_repertoire_meta_fast(repo_name: str, db_path: Optional[str] = None) -> Dict[str, str]:
    """
    Fast, lightweight fetch of repertoire metadata (name, color, description, etc.).
    Uses an in-memory cache and direct sqlite3 query without full SQLAlchemy engine initialization.
    Supports read-only fallback if the database file is in a non-writable location.
    """
    if not repo_name:
        return {}

    target_db_path = db_path or get_repertoire_db_path(repo_name)
    if not target_db_path or not os.path.exists(target_db_path):
        return {}

    abs_db_path = os.path.abspath(target_db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_entry = _meta_fast_cache.get(cache_key)
    if cached_entry is not None and cached_entry[0] == sig:
        return dict(cached_entry[1])

    def _query(conn):
        c = conn.cursor()
        c.execute("SELECT key, value FROM metadata WHERE key IN ('name', 'color', 'description', 'lichess_elo', 'elo')")
        return dict(c.fetchall())

    res = None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        try:
            res = _query(conn)
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Fast meta fetch failed for {repo_name}: {e}")
        return {}

    if res is not None:
        _meta_fast_cache[cache_key] = (_get_db_file_sig(abs_db_path), res)
        return dict(res)
    return {}

def get_repertoire_card_meta_fast(repo_name: str) -> tuple[List[Dict[str, Any]], List[str]]:
    """
    Fetches both repertoire levels and available comment languages (plus stats) in a single SQLite
    connection (when not already cached), avoiding duplicate connection overhead.
    """
    if not repo_name:
        return [], []

    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return [], []

    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)

    cached_levels = _levels_cache.get(cache_key)
    cached_langs = _comment_languages_cache.get(cache_key)
    cached_stats = _comment_language_stats_cache.get(cache_key)
    levels_hit = cached_levels is not None and cached_levels[0] == sig
    langs_hit = cached_langs is not None and cached_langs[0] == sig
    stats_hit = cached_stats is not None and cached_stats[0] == sig

    if levels_hit and langs_hit and stats_hit:
        return cached_levels[1], list(cached_langs[1])

    if not (langs_hit and stats_hit):
        local_hit = _load_local_comment_lang_cache(abs_db_path, sig)
        if local_hit is not None:
            l_langs, l_stats = local_hit
            _comment_languages_cache[cache_key] = (sig, list(l_langs))
            _comment_language_stats_cache[cache_key] = (sig, l_stats)
            cached_langs = (sig, list(l_langs))
            cached_stats = (sig, l_stats)
            langs_hit = True
            stats_hit = True
            if levels_hit:
                return cached_levels[1], list(l_langs)

    if levels_hit and not (langs_hit and stats_hit):
        langs, _ = _fetch_repertoire_comment_language_data_fast(repo_name)
        return cached_levels[1], langs
    if langs_hit and stats_hit:
        return get_repertoire_levels_fast(repo_name), list(cached_langs[1])

    def _query_both(conn):
        c = conn.cursor()
        c.execute('SELECT id, name, "order", target_elo FROM repertoire_levels ORDER BY "order"')
        levels = [{"id": row[0], "name": row[1], "order": row[2], "target_elo": row[3]} for row in c.fetchall()]
        langs, stats = _compute_comment_language_data(conn)
        return levels, langs, stats

    levels, langs, stats = None, None, None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        try:
            levels, langs, stats = _query_both(conn)
        finally:
            conn.close()
    except Exception:
        pass

    post_sig = _get_db_file_sig(abs_db_path)
    if levels is not None:
        _levels_cache[cache_key] = (post_sig, levels)
    else:
        levels = get_repertoire_levels_fast(repo_name)

    if langs is not None and stats is not None:
        _comment_languages_cache[cache_key] = (post_sig, list(langs))
        _comment_language_stats_cache[cache_key] = (post_sig, stats)
        _save_local_comment_lang_cache(abs_db_path, post_sig, langs, stats)
        langs = list(langs)
    else:
        langs, _ = _fetch_repertoire_comment_language_data_fast(repo_name)

    return levels, langs


def get_repertoire_levels_fast(repo_name: str) -> List[Dict[str, Any]]:
    """
    Fast, lightweight fetch of repertoire levels.
    Uses an in-memory cache and falls back to a direct sqlite3 query
    without the overhead of full SQLAlchemy engine initialization and migrations.
    """
    if not repo_name:
        return []

    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return []

    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_entry = _levels_cache.get(cache_key)
    if cached_entry is not None and cached_entry[0] == sig:
        return cached_entry[1]

    def _query(conn):
        c = conn.cursor()
        c.execute('SELECT id, name, "order", target_elo FROM repertoire_levels ORDER BY "order"')
        return [{"id": row[0], "name": row[1], "order": row[2], "target_elo": row[3]} for row in c.fetchall()]

    rows = None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        try:
            rows = _query(conn)
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Fast level fetch failed for {repo_name}: {e}")
        return []

    if rows is not None:
        _levels_cache[cache_key] = (_get_db_file_sig(abs_db_path), rows)
        return rows
    return []


def get_repertoire_elo_coverages_fast(repo_name: str) -> Dict[str, float]:
    """
    Returns {elo_range: coverage_ratio} (0.0..1.0) for a course using a cached
    lightweight read-only sqlite3 query over positions joined with lichess_data.
    """
    if not repo_name:
        return {}
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return {}
    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_entry = _elo_coverages_cache.get(cache_key)
    if cached_entry is not None and cached_entry[0] == sig:
        return dict(cached_entry[1])

    conn = None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        cur = conn.cursor()
        total_pos = cur.execute("SELECT COUNT(id) FROM positions").fetchone()[0] or 0
        if total_pos <= 0:
            _elo_coverages_cache[cache_key] = (_get_db_file_sig(abs_db_path), {})
            return {}
        rows = cur.execute(
            "SELECT ld.elo_range, COUNT(DISTINCT p.id) "
            "FROM positions p "
            "INNER JOIN lichess_data ld ON p.fen = ld.fen "
            "GROUP BY ld.elo_range"
        ).fetchall()
        coverages: Dict[str, float] = {}
        for er, covered in rows:
            if not er:
                continue
            key = str(er).strip().lower()
            if key:
                coverages[key] = min(1.0, (covered or 0) / total_pos)
        _elo_coverages_cache[cache_key] = (_get_db_file_sig(abs_db_path), dict(coverages))
        return coverages
    except Exception:
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def get_repertoire_lichess_elos_fast(repo_name: str) -> Tuple[Optional[str], List[str]]:
    """
    Returns (default_elo, available_elos) for a course using a cached lightweight sqlite3 read.
    available_elos is derived from metadata 'lichess_elos' plus the primary 'lichess_elo',
    and falls back to discovering unrecorded Elos from lichess_data / move_priorities only
    when their coverage strictly exceeds MIN_MULTI_ELO_COVERAGE_RATIO (10%).
    """
    from opening_fenix.core.utils import parse_elo_list
    if not repo_name:
        return None, []
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return None, []
    abs_db_path = os.path.abspath(db_path)
    cache_key = (repo_name, abs_db_path)
    sig = _get_db_file_sig(abs_db_path)
    cached_entry = _lichess_elos_cache.get(cache_key)
    if cached_entry is not None and cached_entry[0] == sig:
        return cached_entry[1][0], list(cached_entry[1][1])

    conn = None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT key, value FROM metadata WHERE key IN ('lichess_elo', 'lichess_elos')")
        meta = dict(cur.fetchall())
        default_elo = (meta.get("lichess_elo") or "").strip().lower() or None
        raw_elos = list(parse_elo_list(meta.get("lichess_elos") or ""))
        try:
            total_pos = cur.execute("SELECT COUNT(id) FROM positions").fetchone()[0] or 0
            if total_pos > 0:
                for er, covered in cur.execute(
                    "SELECT ld.elo_range, COUNT(DISTINCT p.id) "
                    "FROM positions p "
                    "INNER JOIN lichess_data ld ON p.fen = ld.fen "
                    "GROUP BY ld.elo_range"
                ).fetchall():
                    if er and ((covered or 0) / total_pos) > MIN_MULTI_ELO_COVERAGE_RATIO:
                        raw_elos.append(er)
        except Exception:
            pass
        try:
            total_moves = cur.execute("SELECT COUNT(id) FROM moves").fetchone()[0] or 0
            if total_moves > 0:
                for er, covered_moves in cur.execute(
                    "SELECT elo_range, COUNT(DISTINCT move_id) "
                    "FROM move_priorities "
                    "GROUP BY elo_range"
                ).fetchall():
                    if er and ((covered_moves or 0) / total_moves) > MIN_MULTI_ELO_COVERAGE_RATIO:
                        raw_elos.append(er)
        except Exception:
            pass
        elos = parse_elo_list(raw_elos)
        if not elos and default_elo:
            elos = parse_elo_list([default_elo])
        if default_elo not in elos:
            default_elo = elos[0] if elos else None
        _lichess_elos_cache[cache_key] = (_get_db_file_sig(abs_db_path), (default_elo, list(elos)))
        return default_elo, elos
    except Exception:
        return None, []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def get_repertoire_coverage_fast(repo_name: str) -> float:
    """Computes Lichess coverage percentage via lightweight read-only sqlite3 without mutating the DB."""
    if not repo_name:
        return 0.0
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return 0.0
    abs_db_path = os.path.abspath(db_path)
    sig = _get_db_file_sig(abs_db_path)
    local_cov = get_local_ui_cache_section(abs_db_path, sig, "coverage")
    if isinstance(local_cov, dict) and "pct" in local_cov:
        try:
            return min(100.0, float(local_cov["pct"]))
        except (ValueError, TypeError):
            pass

    conn = None
    try:
        conn = connect_sqlite_readonly(abs_db_path, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT key, value FROM metadata WHERE key IN ('lichess_elo', 'cov_cache_count', 'cov_cache_ld', 'cov_cache_pct', 'cov_cache_elo', 'cov_cache_covered')")
        meta = dict(cur.fetchall())
        elo_cat = meta.get("lichess_elo", "N/A")
        total_pos = cur.execute("SELECT COUNT(id) FROM positions").fetchone()[0] or 0
        if total_pos == 0:
            set_local_ui_cache_section(abs_db_path, sig, "coverage", {"total_pos": 0, "total_ld": 0, "elo": elo_cat, "pct": 0.0, "covered": 0})
            return 0.0
        total_ld = cur.execute("SELECT COUNT(id) FROM lichess_data WHERE elo_range = ?", (elo_cat,)).fetchone()[0] or 0
        if (
            str(total_pos) == str(meta.get("cov_cache_count", "-1"))
            and str(total_ld) == str(meta.get("cov_cache_ld", "-1"))
            and meta.get("cov_cache_elo", "") == elo_cat
            and meta.get("cov_cache_pct")
        ):
            try:
                pct = min(100.0, float(meta["cov_cache_pct"]))
                try:
                    covered_val = int(meta.get("cov_cache_covered") or 0)
                except (ValueError, TypeError):
                    covered_val = 0
                set_local_ui_cache_section(abs_db_path, sig, "coverage", {"total_pos": total_pos, "total_ld": total_ld, "elo": elo_cat, "pct": pct, "covered": covered_val})
                return pct
            except (ValueError, TypeError):
                pass
        covered_pos = cur.execute(
            "SELECT COUNT(DISTINCT p.id) FROM positions p "
            "INNER JOIN lichess_data ld ON p.fen = ld.fen WHERE ld.elo_range = ?",
            (elo_cat,),
        ).fetchone()[0] or 0
        pct = min(100.0, (covered_pos / total_pos * 100.0))
        set_local_ui_cache_section(
            abs_db_path,
            sig,
            "coverage",
            {"total_pos": total_pos, "total_ld": total_ld, "elo": elo_cat, "pct": pct, "covered": covered_pos},
        )
        return pct
    except Exception:
        return 0.0
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def fetch_repertoire_info(session: Session, repo_name: str, fast_only: bool = False) -> Dict[str, Any]:
    """Standalone function to fetch repertoire info using a provided session. Safe for background threads."""
    if not session:
        return {"name": repo_name, "levels": [], "moves": "N/A", "level_details": []}

    levels_objs = session.query(RepertoireLevel).order_by(RepertoireLevel.order).all()
    levels = [{"name": l.name, "order": l.order, "target_elo": l.target_elo} for l in levels_objs]
    
    # Batch-load all metadata keys in 1 SQL query instead of 10 individual get_meta() calls
    try:
        all_meta = {k: v for k, v in session.query(Metadata.key, Metadata.value).all()}
    except Exception:
        all_meta = {}

    def _m(key: str, default: str = ""):
        val = all_meta.get(key)
        return val if val is not None else default

    if fast_only:
        return {
            "name": _m("name", repo_name),
            "color": _m("color", "w"),
            "levels": [lvl['name'] for lvl in levels],
            "level_details": [], # Defer counts
            "depth": tr_ui("analysis.loading", "Laden..."), 
            "elo": _m("lichess_elo", "N/A"),
            "coverage_pct": 0,
            "moves": tr_ui("analysis.loading", "Laden..."),
            "description": _m("description", "")
        }

    # 1. Fetch move counts for all levels in a single query
    level_counts = session.query(RepertoireMove.level, func.count(RepertoireMove.move_id))\
        .filter(RepertoireMove.is_active == True)\
        .group_by(RepertoireMove.level).all()
    counts_map = {lvl_order: count for lvl_order, count in level_counts}

    level_details = []
    for lvl in levels:
        count = sum(cnt for ord, cnt in counts_map.items() if ord <= lvl['order'])
        level_details.append({
            "name": lvl['name'],
            "order": lvl['order'],
            "target_elo": lvl['target_elo'],
            "moves": count
        })

    total_moves = sum(counts_map.values())
    
    # Calculate coverage %
    total_pos = session.query(func.count(Position.id)).scalar() or 0
    elo_cat = _m("lichess_elo", "N/A")
    total_ld = session.query(func.count(LichessData.id)).filter(LichessData.elo_range == elo_cat).scalar() or 0
    
    cached_count = _m("cov_cache_count", "-1")
    cached_ld = _m("cov_cache_ld", "-1")
    cached_pct = _m("cov_cache_pct", "")
    cached_elo = _m("cov_cache_elo", "")
    cached_covered = _m("cov_cache_covered", "")
    
    db_path_for_cache = get_repertoire_db_path(repo_name) if repo_name else ""
    abs_db_for_cache = os.path.abspath(db_path_for_cache) if db_path_for_cache and os.path.exists(db_path_for_cache) else ""
    sig_for_cache = _get_db_file_sig(abs_db_for_cache) if abs_db_for_cache else (0, 0, 0, 0)
    local_cov = get_local_ui_cache_section(abs_db_for_cache, sig_for_cache, "coverage") if abs_db_for_cache else None

    if (
        isinstance(local_cov, dict)
        and local_cov.get("total_pos") == total_pos
        and local_cov.get("total_ld") == total_ld
        and local_cov.get("elo") == elo_cat
        and "pct" in local_cov
        and "covered" in local_cov
    ):
        coverage_pct = float(local_cov["pct"])
        covered_pos = int(local_cov["covered"])
    elif (str(total_pos) == str(cached_count) and 
        str(total_ld) == str(cached_ld) and 
        cached_elo == elo_cat and 
        cached_pct and 
        cached_covered):
        coverage_pct = float(cached_pct)
        try:
            covered_pos = int(cached_covered)
        except (ValueError, TypeError):
            covered_pos = 0
        if abs_db_for_cache:
            set_local_ui_cache_section(
                abs_db_for_cache,
                sig_for_cache,
                "coverage",
                {"total_pos": total_pos, "total_ld": total_ld, "elo": elo_cat, "pct": coverage_pct, "covered": covered_pos},
            )
    else:
        covered_pos = session.query(func.count(func.distinct(Position.id)))\
            .join(LichessData, Position.fen == LichessData.fen)\
            .filter(LichessData.elo_range == elo_cat).scalar() or 0
        
        coverage_pct = (covered_pos / total_pos * 100) if total_pos > 0 else 0
        coverage_pct = min(100.0, coverage_pct) # Hard cap at 100%
        
        # Persist only in local UI cache so read-only inspection never mutates synced repertoire DBs
        if abs_db_for_cache:
            set_local_ui_cache_section(
                abs_db_for_cache,
                sig_for_cache,
                "coverage",
                {"total_pos": total_pos, "total_ld": total_ld, "elo": elo_cat, "pct": coverage_pct, "covered": covered_pos},
            )
    
    # Per-Elo coverage (only computed for multi-Elo courses)
    from opening_fenix.core.utils import parse_elo_list
    available_elos = parse_elo_list(_m("lichess_elos", "") or "")
    if not available_elos and elo_cat in ("low", "mid", "high", "masters"):
        available_elos = [elo_cat]
    elo_coverage: Dict[str, float] = {}
    if len(available_elos) > 1 and total_pos > 0:
        grouped = session.query(LichessData.elo_range, func.count(func.distinct(Position.id)))\
            .join(Position, Position.fen == LichessData.fen)\
            .filter(LichessData.elo_range.in_(available_elos))\
            .group_by(LichessData.elo_range).all()
        elo_coverage = {e: min(100.0, c / total_pos * 100) for e, c in grouped}
        for e in available_elos:
            elo_coverage.setdefault(e, 0.0)

    return {
        "name": _m("name", repo_name),
        "color": _m("color", "w"),
        "levels": [lvl['name'] for lvl in levels],
        "level_details": level_details,
        "depth": get_repertoire_analysis_status(repo_name, session),
        "elo": elo_cat,
        "available_elos": available_elos,
        "elo_coverage": elo_coverage,
        "coverage_pct": coverage_pct,
        "covered_pos": covered_pos,
        "total_pos": total_pos,
        "moves": total_moves,
        "description": _m("description", "")
    }

class RepertoireService:
    def __init__(self):
        self.active_repertoire_name = None
        self.is_active_test = False
        self.repo_db = None
        self.repo_session = None
        self._cached_color: Optional[str] = None
        self._cached_start_move: Optional[int] = None
        self._cached_comment_language: Any = _UNSET

    def get_all_repertoires(self) -> List[str]:
        global _cached_all_repos, _cached_all_repos_mtime
        repo_base = os.path.join(get_user_dir(), "repertoires")
        if not os.path.exists(repo_base):
            return []

        test_base = os.path.join(repo_base, "test")
        try:
            repo_mtime = os.path.getmtime(repo_base)
        except OSError:
            repo_mtime = 0
        try:
            test_mtime = os.path.getmtime(test_base) if os.path.exists(test_base) else 0
        except OSError:
            test_mtime = 0
        current_mtime_key = (repo_base, repo_mtime, test_mtime)

        if _cached_all_repos is not None and _cached_all_repos_mtime == current_mtime_key:
            return list(_cached_all_repos)

        files = []

        # Scan normally with fast scandir
        try:
            with os.scandir(repo_base) as it:
                for entry in it:
                    if entry.name != "test" and entry.is_dir():
                        files.append(entry.name)
        except OSError:
            pass

        # Scan test layer
        if os.path.exists(test_base):
            try:
                with os.scandir(test_base) as it:
                    for entry in it:
                        if entry.is_dir():
                            files.append(entry.name)
            except OSError:
                pass

        # Filter only those that actually have a database and deduplicate
        valid_repos = []
        seen = set()
        for repo_name in files:
            if repo_name in seen:
                continue
            db_path = get_repertoire_db_path(repo_name)
            if os.path.exists(db_path) and os.path.getsize(db_path) >= 100:
                try:
                    with open(db_path, "rb") as f:
                        if f.read(16).startswith(b"SQLite format 3\x00"):
                            valid_repos.append(repo_name)
                            seen.add(repo_name)
                except Exception as e:
                    logger.debug(f"Skipping {repo_name} due to read error: {e}")

        from opening_fenix.core.utils import filter_repertoires_by_build_type
        filtered = filter_repertoires_by_build_type(valid_repos)
        _cached_all_repos = filtered
        _cached_all_repos_mtime = current_mtime_key
        return list(filtered)

    def set_active_repertoire(self, repo_name: Optional[str], is_test: Optional[bool] = False, create_if_missing: bool = True) -> None:
        self.close()
        self.active_repertoire_name = repo_name
        self.is_active_test = (is_test is True)
        self._cached_color = None
        self._cached_start_move = None
        self._cached_comment_language = _UNSET
        
        if not repo_name: 
            return

        db_path = get_repertoire_db_path(repo_name, is_test)
        if not create_if_missing and (not db_path or not os.path.exists(db_path)):
            logger.warning(f"Repertoire '{repo_name}' does not exist on disk at {db_path}. Not activating.")
            self.active_repertoire_name = None
            return

        self.repo_db = DatabaseManager(db_path, base=Base)
        self.repo_session = self.repo_db.get_session()

    def close(self) -> None:
        self._cached_color = None
        self._cached_start_move = None
        self._cached_comment_language = _UNSET
        if self.repo_session:
            try:
                self.repo_session.close()
            except Exception:
                pass
            self.repo_session = None
        if self.repo_db:
            try:
                self.repo_db.close()
            except Exception:
                pass
            self.repo_db = None

    def delete_repertoire(self, repo_name: str) -> bool:
        if self.active_repertoire_name == repo_name:
            self.set_active_repertoire(None)
        
        success, _ = delete_repertoire_db(repo_name)
        invalidate_all_repertoires_cache()
        invalidate_repertoire_levels_cache(repo_name, clear_comment_languages=True)
        if success:
            try:
                from opening_fenix.core.services.lichess_todo_service import remove_todo_item
                remove_todo_item(repo_name=repo_name)
            except Exception as e:
                logger.debug(f"Could not remove '{repo_name}' from Lichess To-Do list on delete: {e}")
        return success

    def rename_repertoire(self, old_name: str, new_name: str) -> Tuple[bool, str]:
        """
        Renames the repertoire folder, its internal database file,
        auxiliary SQLite files, and updates all user profiles.
        """
        if not old_name or not new_name or old_name == new_name:
            return False, "Ungültiger oder identischer Name."

        # 1. Validation
        import re
        # Allow letters, digits, spaces, and characters valid in Windows filenames
        # (underscore, hyphen, apostrophe, dot, parens, exclamation, ampersand, plus, comma)
        if not re.match(r"^[a-zA-Z0-9äöüÄÖÜß _\-'\.&!()+,]+$", new_name) or new_name.strip() in (".", ".."):
            return False, "Ungültige Zeichen im Namen."

        old_dir = get_repertoire_dir(old_name)
        new_dir = os.path.join(os.path.dirname(old_dir), new_name)
        
        if os.path.exists(new_dir):
            return False, "Ein Repertoire mit diesem Namen existiert bereits."

        # 2. Close Active Connection & Release all Application Locks (Vital for Windows)
        active_was_old = (self.active_repertoire_name == old_name)
        if active_was_old:
            self.close()

        from opening_fenix.core.utils import release_repertoire_locks
        release_repertoire_locks(old_name)

        import errno
        import gc
        import shutil
        import stat
        from opening_fenix.core.db.meta_utils import wait_without_blocking_ui
        gc.collect()

        def _rename_with_fallback(src, dst, rename_retries=3, move_retries=4, delay=0.05, max_delay=0.2):
            """
            Try os.rename() first (fast, atomic on normal filesystems).
            Falls back immediately on cross-device errors (EXDEV), or after brief
            non-blocking retries (e.g. Google Drive, OneDrive, transient Windows handle)
            to shutil.move() which copies then deletes.
            """
            last_err = None
            for attempt in range(rename_retries):
                try:
                    os.chmod(src, stat.S_IWRITE)
                    os.rename(src, dst)
                    return
                except OSError as e:
                    last_err = e
                    if getattr(e, "errno", None) == errno.EXDEV:
                        break
                    if attempt < rename_retries - 1:
                        release_repertoire_locks(old_name, checkpoint_wal=False)
                        gc.collect()
                        wait_without_blocking_ui(min(delay * (attempt + 1), max_delay))
                except Exception as e:
                    last_err = e
                    if attempt < rename_retries - 1:
                        release_repertoire_locks(old_name, checkpoint_wal=False)
                        gc.collect()
                        wait_without_blocking_ui(min(delay * (attempt + 1), max_delay))

            # Fallback: shutil.move handles cross-device / virtual FS renames
            for attempt in range(move_retries):
                try:
                    logger.warning(
                        f"os.rename failed ({last_err}); falling back to shutil.move: {src} -> {dst} (attempt {attempt + 1}/{move_retries})"
                    )
                    shutil.move(src, dst)
                    return
                except Exception as e:
                    last_err = e
                    if attempt < move_retries - 1:
                        release_repertoire_locks(old_name, checkpoint_wal=False)
                        gc.collect()
                        wait_without_blocking_ui(min(delay * (attempt + 1), max_delay))
            raise OSError(
                f"Could not rename '{src}' to '{dst}' (tried os.rename and shutil.move): {last_err}"
            ) from last_err

        try:
            # 3. Rename Folder with retry + cloud FS fallback
            _rename_with_fallback(old_dir, new_dir)

            # 4. Rename Database File
            old_db = os.path.join(new_dir, f"{old_name}.db")
            new_db = os.path.join(new_dir, f"{new_name}.db")
            if os.path.exists(old_db):
                _rename_with_fallback(old_db, new_db)

            # 5. Rename Auxiliary Files
            for ext in [".db-wal", ".db-shm"]:
                old_aux = os.path.join(new_dir, f"{old_name}{ext}")
                new_aux = os.path.join(new_dir, f"{new_name}{ext}")
                if os.path.exists(old_aux):
                    _rename_with_fallback(old_aux, new_aux)

            # 6. Global Profile Update (Keep learning progress)
            update_repertoire_name_globally(old_name, new_name)


            # 7. Update Metadata inside the DB
            db = None
            session = None
            try:
                db = DatabaseManager(new_db, base=Base)
                session = db.get_session()
                # Update meta "name" (internal display name)
                set_meta(session, "name", new_name)
                session.commit()
            except Exception as e:
                logger.error(f"Renamed files but failed to update internal metadata: {e}")
            finally:
                if session is not None:
                    try:
                        session.close()
                    except Exception:
                        pass
                if db is not None:
                    try:
                        db.close()
                    except Exception:
                        pass
            conn = None
            try:
                conn = sqlite3.connect(new_db, timeout=5)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            
            # 8. Re-load if it was active
            invalidate_all_repertoires_cache()
            invalidate_repertoire_levels_cache(old_name, clear_comment_languages=True)
            invalidate_repertoire_levels_cache(new_name, clear_comment_languages=True)
            try:
                from opening_fenix.core.services.lichess_todo_service import rename_repo_in_todo
                rename_repo_in_todo(old_name, new_name)
            except Exception as e:
                logger.debug(f"Could not rename '{old_name}' -> '{new_name}' in Lichess To-Do list: {e}")

            if active_was_old:
                self.set_active_repertoire(new_name)

            return True, f"Erfolgreich umbenannt in '{new_name}'."

        except Exception as e:
            logger.exception(f"Critical error during repertoire rename from '{old_name}' to '{new_name}': {e}")
            return False, f"Fehler beim Umbenennen: {str(e)}"

    def get_repertoire_levels(self) -> List[Dict[str, Any]]:
        if self.active_repertoire_name:
            cached = get_repertoire_levels_fast(self.active_repertoire_name)
            if cached or not self.repo_session:
                return list(cached)
        return fetch_repertoire_levels(self.repo_session)

    def get_level_info(self, level_order: int) -> Optional[RepertoireLevel]:
        if not self.repo_session: return None
        return self.repo_session.query(RepertoireLevel).filter_by(order=level_order).first()

    def update_level_elo(self, level_order: int, target_elo: int) -> None:
        if not self.repo_session: return
        lvl = self.repo_session.query(RepertoireLevel).filter_by(order=level_order).first()
        if lvl:
            lvl.target_elo = target_elo
            self.repo_session.commit()
            invalidate_repertoire_levels_cache(self.active_repertoire_name)

    def get_repertoire_info(self, fast_only=False) -> Dict[str, Any]:
        return fetch_repertoire_info(self.repo_session, self.active_repertoire_name, fast_only=fast_only)

    def set_repertoire_description(self, description: str) -> None:
        if not self.repo_session: return
        set_meta(self.repo_session, "description", description)
        self.repo_session.commit()
        invalidate_repertoire_meta_cache(self.active_repertoire_name)

    def get_repertoire_color(self) -> str:
        if not self.repo_session: return 'w'
        if self._cached_color is None:
            self._cached_color = get_meta(self.repo_session, "color", "w")
        return self._cached_color

    def get_comment_language(self, default: str = "auto") -> str:
        if not self.repo_session:
            return default
        if self._cached_comment_language is _UNSET:
            self._cached_comment_language = get_meta(self.repo_session, "comment_language", None)
        return self._cached_comment_language if self._cached_comment_language is not None else default

    def get_start_move(self) -> int:
        if not self.repo_session: return 1
        if self._cached_start_move is not None:
            return self._cached_start_move
        try:
            val = get_meta(self.repo_session, "start_move", 1)
            self._cached_start_move = int(val) if val is not None else 1
        except (ValueError, TypeError):
            self._cached_start_move = 1
        return self._cached_start_move

    def get_all_moves(self) -> List[Move]:
        if not self.repo_session: return []
        return self.repo_session.query(Move).all()

    def get_all_active_repertoire_moves(self) -> List[RepertoireMove]:
        if not self.repo_session: return []
        return self.repo_session.query(RepertoireMove).filter(RepertoireMove.is_active == True).all()

    def move_all_to_level(self, level: int) -> int:
        if not self.repo_session: return 0
        from opening_fenix.core.db.models import RepertoireMove
        updated_count = self.repo_session.query(RepertoireMove).filter(RepertoireMove.is_active == True).update({"level": level})
        self.repo_session.commit()
        return updated_count

    def get_move_all_to_level_impact(self, target_level: int) -> Dict[str, Any]:
        if not self.repo_session:
            return {
                'total_moves': 0,
                'target_level': target_level,
                'target_level_name': str(target_level),
                'distribution': [],
                'moves_changing': 0,
                'moves_unchanged': 0
            }
        from opening_fenix.core.db.models import RepertoireMove
        from sqlalchemy import func

        levels = self.get_repertoire_levels()
        levels_map = {lvl['order']: lvl['name'] for lvl in levels}
        target_name = levels_map.get(target_level, f"Level {target_level}")

        rows = self.repo_session.query(RepertoireMove.level, func.count(RepertoireMove.id))\
            .filter(RepertoireMove.is_active == True)\
            .group_by(RepertoireMove.level)\
            .order_by(RepertoireMove.level)\
            .all()

        total = 0
        changing = 0
        unchanged = 0
        distribution = []

        for lvl_order, count in rows:
            name = levels_map.get(lvl_order, f"Level {lvl_order}")
            total += count
            if lvl_order == target_level:
                unchanged += count
            else:
                changing += count
            distribution.append({
                'order': lvl_order,
                'name': name,
                'count': count,
                'is_target': (lvl_order == target_level)
            })

        return {
            'total_moves': total,
            'target_level': target_level,
            'target_level_name': target_name,
            'distribution': distribution,
            'moves_changing': changing,
            'moves_unchanged': unchanged
        }

    def check_logical_integrity(self) -> int:
        """
        Checks for orphaned moves in the database (moves pointing to missing positions).
        Returns the number of orphaned moves found.
        """
        if not self.repo_session: return 0
        try:
            from sqlalchemy import text
            with self.repo_session.bind.connect() as conn:
                result = conn.execute(text(
                    "SELECT COUNT(*) FROM moves m "
                    "WHERE NOT EXISTS (SELECT 1 FROM positions p WHERE p.id = m.from_position_id) "
                    "OR NOT EXISTS (SELECT 1 FROM positions p WHERE p.id = m.to_position_id)"
                )).scalar()
                return int(result or 0)
        except Exception as e:
            logger.error(f"Error checking logical integrity: {e}")
            return 0

    def repair_logical_integrity(self) -> int:
        """
        Deletes orphaned moves to restore database consistency.
        Returns the number of deleted moves.
        """
        if not self.repo_session: return 0
        try:
            from sqlalchemy import text
            with self.repo_session.bind.connect() as conn:
                # 1. Delete associated repertoire_moves first
                conn.execute(text(
                    "DELETE FROM repertoire_moves WHERE move_id IN ("
                    "SELECT id FROM moves WHERE from_position_id NOT IN (SELECT id FROM positions) "
                    "OR to_position_id NOT IN (SELECT id FROM positions))"
                ))
                # 2. Delete the orphaned moves
                result = conn.execute(text(
                    "DELETE FROM moves WHERE from_position_id NOT IN (SELECT id FROM positions) "
                    "OR to_position_id NOT IN (SELECT id FROM positions)"
                ))
                conn.commit()
                deleted = result.rowcount
                logger.info(f"Repaired logical integrity: {deleted} orphaned moves deleted.")
                return deleted
        except Exception as e:
            logger.error(f"Error repairing logical integrity: {e}")
            return 0

def copy_repertoire_comments(repo_name: str, src_lang: str, target_lang: str, overwrite: bool = False, remove_source: bool = False) -> Tuple[bool, str, int]:
    """
    Copies or transfers comments from src_lang to target_lang across all positions in the given repertoire database.
    If remove_source is True, deletes comments from src_lang after copying (move operation).
    
    Args:
        repo_name: Name of the repertoire.
        src_lang: Language code of the source comments (e.g. 'de', 'en').
        target_lang: Language code of the target comments (e.g. 'en', 'de').
        overwrite: If True, overwrites existing target language comments. If False, only fills empty target comments.
        remove_source: If True, removes comments from src_lang after transferring.
        
    Returns:
        (success: bool, message: str, count_modified: int)
    """
    from opening_fenix.core.utils import get_repertoire_db_path, get_multilingual_comment_dict, format_multilingual_comment
    from opening_fenix.core.db.database import DatabaseManager, commit_with_retry
    from opening_fenix.core.db.models import Position
    
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return False, tr_ui("repo_settings.msg_db_not_found", "Repertoire-Datenbank nicht gefunden."), 0
        
    src_key = src_lang.lower().strip()
    target_key = target_lang.lower().strip()
    
    if src_key == target_key:
        return False, tr_ui("repo_settings.msg_same_lang", "Quell- und Zielsprache müssen unterschiedlich sein."), 0

    db = DatabaseManager(db_path)
    session = db.get_session()
    
    try:
        positions = session.query(Position).filter(
            Position.comment.isnot(None),
            Position.comment != ""
        ).all()
        
        count = 0
        for pos in positions:
            cdict = get_multilingual_comment_dict(pos.comment)
            src_text = cdict.get(src_key)
            if src_text and src_text.strip():
                existing_target = cdict.get(target_key)
                if overwrite or not existing_target or not existing_target.strip():
                    cdict[target_key] = src_text.strip()
                    if remove_source and src_key in cdict:
                        del cdict[src_key]
                    pos.comment = format_multilingual_comment(cdict)
                    count += 1
                    
        if count > 0:
            clear_repertoire_comment_languages_meta(session, repo_name)
            commit_with_retry(session)
            
        session.close()
        db.close()
        if remove_source:
            msg = tr_ui("repo_settings.msg_transfer_move_success", "{count} Kommentare von '{src}' nach '{target}' verschoben.", count=count, src=src_key.upper(), target=target_key.upper())
        else:
            msg = tr_ui("repo_settings.msg_transfer_success", "{count} Kommentare von '{src}' nach '{target}' übertragen.", count=count, src=src_key.upper(), target=target_key.upper())
        return True, msg, count
    except Exception as e:
        session.rollback()
        session.close()
        db.close()
        return False, tr_ui("repo_settings.msg_transfer_error", "Fehler beim Übertragen der Kommentare: {error}", error=str(e)), 0


def copy_repertoire_variations(repo_name: str, src_lang: str, target_lang: str, overwrite: bool = False, remove_source: bool = False) -> Tuple[bool, str, int]:
    """
    Copies or moves variation names (variation_1, variation_2, variation_3) from src_lang to target_lang
    across all positions in the given repertoire database.
    If remove_source is True, removes variation name from src_lang after copying (move operation).
    Also updates downstream cached variations (cached_v1, cached_v2, cached_v3).
    
    Args:
        repo_name: Name of the repertoire.
        src_lang: Language code of the source variation (e.g. 'de', 'en').
        target_lang: Language code of the target variation (e.g. 'en', 'de').
        overwrite: If True, overwrites existing target language variation. If False, only fills empty target variations.
        remove_source: If True, removes variation name from src_lang after transferring.
        
    Returns:
        (success: bool, message: str, count_modified: int)
    """
    from opening_fenix.core.utils import get_repertoire_db_path, get_multilingual_variation_dict, format_multilingual_variation
    from opening_fenix.core.db.database import DatabaseManager, commit_with_retry
    from opening_fenix.core.db.models import Position
    from opening_fenix.core.db.meta_utils import rebuild_cached_names_fast
    
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return False, tr_ui("repo_settings.msg_db_not_found", "Repertoire-Datenbank nicht gefunden."), 0
        
    src_key = src_lang.lower().strip()
    target_key = target_lang.lower().strip()
    
    if src_key == target_key:
        return False, tr_ui("repo_settings.msg_same_lang", "Quell- und Zielsprache müssen unterschiedlich sein."), 0

    db = DatabaseManager(db_path)
    session = db.get_session()
    
    try:
        from sqlalchemy import or_
        positions = session.query(Position).filter(
            or_(
                (Position.variation_1.isnot(None)) & (Position.variation_1 != ""),
                (Position.variation_2.isnot(None)) & (Position.variation_2 != ""),
                (Position.variation_3.isnot(None)) & (Position.variation_3 != "")
            )
        ).all()
        
        count = 0
        for pos in positions:
            pos_modified = False
            for attr in ('variation_1', 'variation_2', 'variation_3'):
                val = getattr(pos, attr)
                if not val or not str(val).strip():
                    continue
                vdict = get_multilingual_variation_dict(val, default_lang=src_key)
                src_text = vdict.get(src_key)
                if src_text and src_text.strip():
                    existing_target = vdict.get(target_key)
                    if overwrite or not existing_target or not existing_target.strip():
                        vdict[target_key] = src_text.strip()
                        if remove_source and src_key in vdict:
                            del vdict[src_key]
                        new_val = format_multilingual_variation(vdict)
                        setattr(pos, attr, new_val if new_val else None)
                        pos_modified = True
            if pos_modified:
                count += 1
                    
        if count > 0:
            commit_with_retry(session)
            # Rebuild downstream inheritance at high speed (in-memory graph traversal + bulk update)
            rebuild_cached_names_fast(session)
            
        session.close()
        db.close()
        if remove_source:
            msg = tr_ui("repo_settings.msg_transfer_var_move_success", "{count} Variantennamen von '{src}' nach '{target}' verschoben.", count=count, src=src_key.upper(), target=target_key.upper())
        else:
            msg = tr_ui("repo_settings.msg_transfer_var_success", "{count} Variantennamen von '{src}' nach '{target}' kopiert.", count=count, src=src_key.upper(), target=target_key.upper())
        return True, msg, count
    except Exception as e:
        session.rollback()
        session.close()
        db.close()
        return False, tr_ui("repo_settings.msg_transfer_var_error", "Fehler beim Kopieren der Variantennamen: {error}", error=str(e)), 0


