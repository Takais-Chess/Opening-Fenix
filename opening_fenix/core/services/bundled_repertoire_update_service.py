import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from opening_fenix.core import config_service
from opening_fenix.core.chess_text import (
    combine_comments,
    format_multilingual_comment,
    get_multilingual_comment_dict,
)
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import (
    LichessData,
    Move,
    MovePriority,
    Position,
    RepertoireLevel,
    RepertoireMove,
)
from opening_fenix.core.logger import logger
from opening_fenix.core.services.repair_service import repair_repertoire_health
from opening_fenix.core.utils import (
    get_custom_data_dir,
    get_user_dir,
    is_example_repertoire,
    is_public_version,
)

ACTION_KEEP = "keep"
ACTION_REPLACE = "replace"
ACTION_MERGE = "merge"

_IGNORED_EXTRA_EXTS = (".db", ".db-wal", ".db-shm", ".tmp", ".lock", ".pgi")
_IGNORED_EXTRA_NAMES = frozenset({".gitkeep", "thumbs.db", "desktop.ini"})


@dataclass
class MergeOptions:
    """User-configurable conflict resolution rules for merging a bundled course into an existing one."""

    comment_policy: str = "keep_mine"  # "keep_mine" | "use_new" | "combine"
    level_policy: str = "keep_mine"  # "keep_mine" | "use_new"
    annotation_policy: str = "keep_mine"  # "keep_mine" | "use_new" (variation names & NAGs)
    extra_files_policy: str = "add_missing"  # "add_missing" | "overwrite"


@dataclass
class RepertoireDiffSummary:
    """Semantic diff between a user's installed repertoire and a newly bundled repertoire."""

    repo_name: str
    user_dir_path: str
    user_db_path: str
    bundled_dir_path: str
    bundled_db_path: str
    bundled_sha256: str
    moves_added: int = 0
    moves_removed: int = 0
    move_level_changes: int = 0
    levels_added: List[str] = field(default_factory=list)
    levels_removed: List[str] = field(default_factory=list)
    levels_renamed: List[Tuple[str, str]] = field(default_factory=list)
    comments_added: int = 0
    comments_edited: int = 0
    variations_changed: int = 0
    nags_changed: int = 0
    extra_files_added: int = 0
    extra_files_modified: int = 0

    @property
    def has_changes(self) -> bool:
        return bool(
            self.moves_added
            or self.moves_removed
            or self.move_level_changes
            or self.levels_added
            or self.levels_removed
            or self.levels_renamed
            or self.comments_added
            or self.comments_edited
            or self.variations_changed
            or self.nags_changed
            or self.extra_files_added
            or self.extra_files_modified
        )


def compute_file_sha256(file_path: str) -> str:
    """Computes the SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_db_in_dir(repo_dir: str, repo_name: str) -> Optional[str]:
    """Locates the primary SQLite .db file inside a repertoire folder."""
    expected = os.path.join(repo_dir, f"{repo_name}.db")
    if os.path.isfile(expected):
        return expected
    try:
        for fname in sorted(os.listdir(repo_dir)):
            if fname.lower().endswith(".db"):
                full = os.path.join(repo_dir, fname)
                if os.path.isfile(full):
                    return full
    except OSError:
        pass
    return None


def _connect_readonly(db_path: str) -> sqlite3.Connection:
    """Opens a SQLite database in read-only mode when possible."""
    try:
        uri = "file:" + db_path.replace("\\", "/").replace("?", "%3F").replace("#", "%23") + "?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        return sqlite3.connect(db_path, timeout=5.0)


def _normalize_text(text: str) -> str:
    return " ".join((text or "").split()).strip()


def _read_snapshot(db_path: str) -> dict:
    """Reads a lightweight semantic snapshot of a repertoire DB for diffing."""
    conn = _connect_readonly(db_path)
    try:
        cur = conn.cursor()
        tables = {
            row[0]
            for row in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        positions: Dict[str, dict] = {}
        pos_id_to_fen: Dict[int, str] = {}
        if "positions" in tables:
            for pid, fen, comment, v1, v2, v3 in cur.execute(
                "SELECT id, fen, comment, variation_1, variation_2, variation_3 FROM positions"
            ):
                if not fen:
                    continue
                pos_id_to_fen[pid] = fen
                positions[fen] = {
                    "comment": comment or "",
                    "vars": (v1 or "", v2 or "", v3 or ""),
                }

        move_id_to_key: Dict[int, Tuple[str, str]] = {}
        move_nags: Dict[Tuple[str, str], int] = {}
        if "moves" in tables:
            for mid, from_id, uci, nag in cur.execute(
                "SELECT id, from_position_id, uci, nag FROM moves"
            ):
                from_fen = pos_id_to_fen.get(from_id)
                if from_fen and uci:
                    key = (from_fen, uci)
                    move_id_to_key[mid] = key
                    move_nags[key] = int(nag or 0)

        active_moves: Dict[Tuple[str, str], int] = {}
        if "repertoire_moves" in tables:
            for mid, level, is_active in cur.execute(
                "SELECT move_id, level, is_active FROM repertoire_moves"
            ):
                if is_active is not None and not is_active:
                    continue
                key = move_id_to_key.get(mid)
                if key:
                    active_moves[key] = int(level if level is not None else 1)

        levels: Dict[int, Tuple[str, int]] = {}
        if "repertoire_levels" in tables:
            for order_val, name, target_elo in cur.execute(
                'SELECT "order", name, target_elo FROM repertoire_levels'
            ):
                if order_val is not None:
                    levels[int(order_val)] = (name or f"Level {order_val}", int(target_elo or 1500))

        return {
            "positions": positions,
            "active_moves": active_moves,
            "move_nags": move_nags,
            "levels": levels,
        }
    finally:
        conn.close()


def _list_extra_files(repo_dir: str) -> Dict[str, str]:
    """Maps relative POSIX paths of non-DB asset files in a repertoire folder to absolute paths."""
    result: Dict[str, str] = {}
    if not os.path.isdir(repo_dir):
        return result
    for root, _, files in os.walk(repo_dir):
        for fname in files:
            low = fname.lower()
            if low in _IGNORED_EXTRA_NAMES or low.endswith(_IGNORED_EXTRA_EXTS):
                continue
            abs_p = os.path.join(root, fname)
            rel_p = os.path.relpath(abs_p, repo_dir).replace("\\", "/")
            result[rel_p] = abs_p
    return result


def compute_repertoire_diff(
    repo_name: str,
    user_dir_path: str,
    user_db_path: str,
    bundled_dir_path: str,
    bundled_db_path: str,
    bundled_sha256: Optional[str] = None,
) -> RepertoireDiffSummary:
    """Computes a semantic diff between a user's repertoire and a bundled repertoire."""
    sha = bundled_sha256 or compute_file_sha256(bundled_db_path)
    user_snap = _read_snapshot(user_db_path)
    bundled_snap = _read_snapshot(bundled_db_path)

    u_moves = user_snap["active_moves"]
    b_moves = bundled_snap["active_moves"]
    u_keys = set(u_moves.keys())
    b_keys = set(b_moves.keys())
    common_keys = u_keys & b_keys

    moves_added = len(b_keys - u_keys)
    moves_removed = len(u_keys - b_keys)
    move_level_changes = sum(1 for k in common_keys if u_moves[k] != b_moves[k])

    u_levels = user_snap["levels"]
    b_levels = bundled_snap["levels"]
    levels_added = [b_levels[o][0] for o in sorted(set(b_levels) - set(u_levels))]
    levels_removed = [u_levels[o][0] for o in sorted(set(u_levels) - set(b_levels))]
    levels_renamed = [
        (u_levels[o][0], b_levels[o][0])
        for o in sorted(set(u_levels) & set(b_levels))
        if u_levels[o][0] != b_levels[o][0]
    ]

    comments_added = 0
    comments_edited = 0
    variations_changed = 0
    u_pos = user_snap["positions"]
    b_pos = bundled_snap["positions"]

    for fen, b_data in b_pos.items():
        u_data = u_pos.get(fen)
        b_cdict = get_multilingual_comment_dict(b_data["comment"])
        u_cdict = get_multilingual_comment_dict(u_data["comment"]) if u_data else {}

        if b_cdict:
            has_new_lang = any(lang not in u_cdict for lang in b_cdict)
            has_edited_lang = any(
                lang in u_cdict and _normalize_text(u_cdict[lang]) != _normalize_text(b_cdict[lang])
                for lang in b_cdict
            )
            if has_new_lang:
                comments_added += 1
            if has_edited_lang:
                comments_edited += 1

        if u_data is not None and b_data["vars"] != u_data["vars"]:
            variations_changed += 1

    u_nags = user_snap["move_nags"]
    b_nags = bundled_snap["move_nags"]
    nags_changed = sum(
        1 for k in common_keys if u_nags.get(k, 0) != b_nags.get(k, 0)
    )

    extra_added = 0
    extra_modified = 0
    u_extras = _list_extra_files(user_dir_path)
    b_extras = _list_extra_files(bundled_dir_path)
    for rel_p, b_abs in b_extras.items():
        u_abs = u_extras.get(rel_p)
        if not u_abs:
            extra_added += 1
        elif compute_file_sha256(u_abs) != compute_file_sha256(b_abs):
            extra_modified += 1

    return RepertoireDiffSummary(
        repo_name=repo_name,
        user_dir_path=user_dir_path,
        user_db_path=user_db_path,
        bundled_dir_path=bundled_dir_path,
        bundled_db_path=bundled_db_path,
        bundled_sha256=sha,
        moves_added=moves_added,
        moves_removed=moves_removed,
        move_level_changes=move_level_changes,
        levels_added=levels_added,
        levels_removed=levels_removed,
        levels_renamed=levels_renamed,
        comments_added=comments_added,
        comments_edited=comments_edited,
        variations_changed=variations_changed,
        nags_changed=nags_changed,
        extra_files_added=extra_added,
        extra_files_modified=extra_modified,
    )


def _get_default_bundled_sources() -> List[str]:
    """Returns candidate root directories that may contain a bundled 'repertoires' folder."""
    sources: List[str] = []
    if getattr(sys, "frozen", False):
        sources.append(os.path.dirname(sys.executable))
        if hasattr(sys, "_MEIPASS"):
            sources.append(sys._MEIPASS)
    current_dir = os.path.dirname(os.path.abspath(__file__))  # core/services
    core_dir = os.path.dirname(current_dir)  # core
    pkg_dir = os.path.dirname(core_dir)  # opening_fenix
    root_dir = os.path.dirname(pkg_dir)  # project root
    sources.append(root_dir)
    return sources


def _collect_deleted_cloud_repos(user_dir: str) -> set:
    deleted = set()
    try:
        local_sync_state_path = os.path.join(user_dir, "local_sync_state.json")
        if os.path.exists(local_sync_state_path):
            import json
            with open(local_sync_state_path, "r", encoding="utf-8") as f_st:
                st_data = json.load(f_st)
                if isinstance(st_data, dict):
                    deleted.update(st_data.get("known_deleted_repertoires", []))
        cloud_dir_active = get_custom_data_dir()
        if cloud_dir_active:
            manifest_path = os.path.join(cloud_dir_active, "cloud_sync", "sync_manifest.json")
            if os.path.exists(manifest_path):
                import json
                with open(manifest_path, "r", encoding="utf-8") as f_mf:
                    mf_data = json.load(f_mf)
                    if isinstance(mf_data, dict):
                        deleted.update((mf_data.get("deleted_repertoires") or {}).keys())
    except Exception:
        pass
    return deleted


def find_bundled_repertoire_updates(
    user_dir: Optional[str] = None,
    bundled_sources: Optional[Sequence[str]] = None,
    is_public: Optional[bool] = None,
) -> List[RepertoireDiffSummary]:
    """
    Compares bundled repertoires shipped with the installer against existing user repertoires.
    Returns semantic diffs only for courses that:
      - match the active build type (example courses for Public, non-example for Private),
      - already exist in the user's repertoires folder,
      - have not already been handled/dismissed for this exact bundled .db SHA-256 hash,
      - and actually contain semantic differences.
    """
    u_dir = user_dir or get_user_dir()
    dest_folder = os.path.join(u_dir, "repertoires")
    if not os.path.isdir(dest_folder):
        return []

    dest_folder_abs = os.path.normcase(os.path.abspath(dest_folder))
    sources = list(bundled_sources) if bundled_sources is not None else _get_default_bundled_sources()
    is_pub = is_public_version() if is_public is None else bool(is_public)

    cfg = config_service.load_config(user_dir=u_dir)
    seen_hashes: Dict[str, str] = cfg.get("bundled_repertoire_seen_hashes") or {}
    if not isinstance(seen_hashes, dict):
        seen_hashes = {}

    deleted_cloud_repos = _collect_deleted_cloud_repos(u_dir)
    checked_repos = set()
    updates: List[RepertoireDiffSummary] = []
    seen_hashes_dirty = False

    for src in sources:
        src_folder = os.path.join(src, "repertoires")
        if not os.path.isdir(src_folder):
            continue
        if os.path.normcase(os.path.abspath(src_folder)) == dest_folder_abs:
            continue

        try:
            items = sorted(os.listdir(src_folder))
        except OSError:
            continue

        for item in items:
            if item in checked_repos or item in deleted_cloud_repos:
                continue
            if item.lower() == "test" or item.lower().endswith(".assets"):
                continue

            b_dir = os.path.join(src_folder, item)
            u_repo_dir = os.path.join(dest_folder, item)
            if not os.path.isdir(b_dir) or not os.path.isdir(u_repo_dir):
                continue

            is_ex = is_example_repertoire(item)
            if is_pub and not is_ex:
                continue
            if not is_pub and is_ex:
                continue

            checked_repos.add(item)

            b_db = _find_db_in_dir(b_dir, item)
            u_db = _find_db_in_dir(u_repo_dir, item)
            if not b_db or not u_db:
                continue

            try:
                b_sha = compute_file_sha256(b_db)
                if seen_hashes.get(item) == b_sha:
                    continue

                # Fast-path: identical DB file and identical extra files
                u_sha = compute_file_sha256(u_db)
                if u_sha == b_sha:
                    u_extras = _list_extra_files(u_repo_dir)
                    b_extras = _list_extra_files(b_dir)
                    if set(b_extras.keys()).issubset(set(u_extras.keys())) and all(
                        compute_file_sha256(u_extras[k]) == compute_file_sha256(b_extras[k])
                        for k in b_extras
                    ):
                        seen_hashes[item] = b_sha
                        seen_hashes_dirty = True
                        continue

                diff = compute_repertoire_diff(
                    repo_name=item,
                    user_dir_path=u_repo_dir,
                    user_db_path=u_db,
                    bundled_dir_path=b_dir,
                    bundled_db_path=b_db,
                    bundled_sha256=b_sha,
                )
                if diff.has_changes:
                    updates.append(diff)
                else:
                    seen_hashes[item] = b_sha
                    seen_hashes_dirty = True
            except Exception as ex:
                logger.warning(f"Bundled repertoire diff failed for '{item}': {ex}")

    if seen_hashes_dirty:
        try:
            cfg["bundled_repertoire_seen_hashes"] = seen_hashes
            config_service.save_config(cfg, user_dir=u_dir)
        except Exception as ex:
            logger.debug(f"Could not persist seen bundled hashes: {ex}")

    return updates


def _merge_comment_strings(user_comment: str, bundled_comment: str, policy: str) -> str:
    """Merges two position comments (multilingual JSON or plain text) according to policy."""
    b_dict = get_multilingual_comment_dict(bundled_comment or "")
    if not b_dict:
        return user_comment or ""

    u_dict = get_multilingual_comment_dict(user_comment or "")
    if not u_dict:
        return bundled_comment

    merged = dict(u_dict)
    for lang, b_val in b_dict.items():
        if not b_val:
            continue
        if lang not in merged or not merged[lang]:
            # Always fill missing languages
            merged[lang] = b_val
        elif _normalize_text(merged[lang]) != _normalize_text(b_val):
            if policy == "use_new":
                merged[lang] = b_val
            elif policy == "combine":
                combined_raw = combine_comments(
                    format_multilingual_comment({lang: merged[lang]}),
                    format_multilingual_comment({lang: b_val}),
                    default_lang=lang,
                )
                c_dict = get_multilingual_comment_dict(combined_raw, default_lang=lang)
                merged[lang] = c_dict.get(lang, merged[lang])
            # "keep_mine": leave merged[lang] unchanged

    return format_multilingual_comment(merged)


def merge_repertoire_dbs(
    user_db_path: str,
    bundled_db_path: str,
    options: Optional[MergeOptions] = None,
) -> dict:
    """
    Additively merges a bundled repertoire SQLite database into a user's repertoire database.
    Never deletes user moves; resolves conflicts using `options` and runs repair_repertoire_health().
    """
    opts = options or MergeOptions()
    stats = {
        "levels_added": 0,
        "positions_added": 0,
        "moves_added": 0,
        "repertoire_moves_added": 0,
        "levels_updated": 0,
        "comments_updated": 0,
    }

    # 1. Read bundled DB completely into memory (read-only)
    b_conn = _connect_readonly(bundled_db_path)
    try:
        b_cur = b_conn.cursor()
        b_tables = {
            r[0] for r in b_cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        b_levels = []
        if "repertoire_levels" in b_tables:
            b_levels = b_cur.execute(
                'SELECT name, "order", target_elo FROM repertoire_levels ORDER BY "order"'
            ).fetchall()

        b_pos_by_id: Dict[int, str] = {}
        b_positions: List[dict] = []
        if "positions" in b_tables:
            cols = {r[1] for r in b_cur.execute("PRAGMA table_info(positions)").fetchall()}
            sel = [
                "id",
                "fen",
                "comment" if "comment" in cols else "NULL",
                "variation_1" if "variation_1" in cols else "NULL",
                "variation_2" if "variation_2" in cols else "NULL",
                "variation_3" if "variation_3" in cols else "NULL",
                "analysis_depth" if "analysis_depth" in cols else "NULL",
                "good_moves" if "good_moves" in cols else "NULL",
                "popularity" if "popularity" in cols else "0",
                "popularity_elo" if "popularity_elo" in cols else "NULL",
                "engine_eval" if "engine_eval" in cols else "NULL",
                "is_hole_exempt" if "is_hole_exempt" in cols else "0",
                "hole_exempt_modes" if "hole_exempt_modes" in cols else "''",
                "is_explanatory_comment" if "is_explanatory_comment" in cols else "0",
            ]
            for row in b_cur.execute(f"SELECT {', '.join(sel)} FROM positions"):
                pid, fen = row[0], row[1]
                if not fen:
                    continue
                b_pos_by_id[pid] = fen
                b_positions.append(
                    {
                        "fen": fen,
                        "comment": row[2],
                        "variation_1": row[3],
                        "variation_2": row[4],
                        "variation_3": row[5],
                        "analysis_depth": row[6],
                        "good_moves": row[7],
                        "popularity": row[8],
                        "popularity_elo": row[9],
                        "engine_eval": row[10],
                        "is_hole_exempt": bool(row[11]),
                        "hole_exempt_modes": row[12] or "",
                        "is_explanatory_comment": bool(row[13]),
                    }
                )

        b_move_by_id: Dict[int, Tuple[str, str]] = {}
        b_moves: List[dict] = []
        if "moves" in b_tables:
            for mid, fid, tid, uci, san, prio, nag in b_cur.execute(
                "SELECT id, from_position_id, to_position_id, uci, san, priority_score, nag FROM moves"
            ):
                from_fen = b_pos_by_id.get(fid)
                to_fen = b_pos_by_id.get(tid)
                if from_fen and to_fen and uci:
                    b_move_by_id[mid] = (from_fen, uci)
                    b_moves.append(
                        {
                            "from_fen": from_fen,
                            "to_fen": to_fen,
                            "uci": uci,
                            "san": san or uci,
                            "priority_score": float(prio or 0.0),
                            "nag": int(nag or 0),
                        }
                    )

        b_rep_moves: List[Tuple[str, str, int]] = []
        if "repertoire_moves" in b_tables:
            for mid, level, is_active in b_cur.execute(
                "SELECT move_id, level, is_active FROM repertoire_moves"
            ):
                if is_active is not None and not is_active:
                    continue
                key = b_move_by_id.get(mid)
                if key:
                    b_rep_moves.append((key[0], key[1], int(level if level is not None else 1)))

        b_lichess = []
        if "lichess_data" in b_tables:
            b_lichess = b_cur.execute(
                "SELECT fen, elo_range, moves_json FROM lichess_data"
            ).fetchall()

        b_move_prios = []
        if "move_priorities" in b_tables:
            for mid, elo_range, prio in b_cur.execute(
                "SELECT move_id, elo_range, priority_score FROM move_priorities"
            ):
                key = b_move_by_id.get(mid)
                if key and elo_range:
                    b_move_prios.append((key[0], key[1], elo_range, float(prio or 0.0)))
    finally:
        b_conn.close()

    # 2. Apply merge into user DB via SQLAlchemy
    db = DatabaseManager(user_db_path)
    session = db.get_session()
    try:
        # Levels
        u_levels_by_order = {lvl.order: lvl for lvl in session.query(RepertoireLevel).all()}
        for name, order_val, target_elo in b_levels:
            if order_val not in u_levels_by_order:
                lvl = RepertoireLevel(
                    name=name or f"Level {order_val}",
                    order=int(order_val),
                    target_elo=int(target_elo or 1500),
                )
                session.add(lvl)
                u_levels_by_order[int(order_val)] = lvl
                stats["levels_added"] += 1
            elif opts.level_policy == "use_new":
                existing_lvl = u_levels_by_order[order_val]
                if name:
                    existing_lvl.name = name
                if target_elo is not None:
                    existing_lvl.target_elo = int(target_elo)

        # Positions
        u_pos_by_fen = {p.fen: p for p in session.query(Position).all()}
        for bp in b_positions:
            fen = bp["fen"]
            existing = u_pos_by_fen.get(fen)
            if existing is None:
                new_p = Position(
                    fen=fen,
                    comment=bp["comment"],
                    variation_1=bp["variation_1"],
                    variation_2=bp["variation_2"],
                    variation_3=bp["variation_3"],
                    analysis_depth=bp["analysis_depth"],
                    good_moves=bp["good_moves"],
                    popularity=bp["popularity"] or 0,
                    popularity_elo=bp["popularity_elo"],
                    engine_eval=bp["engine_eval"],
                    is_hole_exempt=bp["is_hole_exempt"],
                    hole_exempt_modes=bp.get("hole_exempt_modes", ""),
                    is_explanatory_comment=bp["is_explanatory_comment"],
                )
                session.add(new_p)
                u_pos_by_fen[fen] = new_p
                stats["positions_added"] += 1
            else:
                # Comments
                if bp["comment"]:
                    new_comment = _merge_comment_strings(
                        existing.comment or "", bp["comment"], opts.comment_policy
                    )
                    if new_comment != (existing.comment or ""):
                        existing.comment = new_comment
                        stats["comments_updated"] += 1

                # Variation labels
                b_has_vars = any(bp[k] for k in ("variation_1", "variation_2", "variation_3"))
                u_has_vars = any(
                    getattr(existing, k) for k in ("variation_1", "variation_2", "variation_3")
                )
                if opts.annotation_policy == "use_new":
                    if b_has_vars:
                        existing.variation_1 = bp["variation_1"]
                        existing.variation_2 = bp["variation_2"]
                        existing.variation_3 = bp["variation_3"]
                elif not u_has_vars and b_has_vars:
                    existing.variation_1 = bp["variation_1"]
                    existing.variation_2 = bp["variation_2"]
                    existing.variation_3 = bp["variation_3"]

                # Technical/cached analysis fields (always take richer data)
                b_depth = bp["analysis_depth"] or 0
                u_depth = existing.analysis_depth or 0
                if b_depth > u_depth:
                    existing.analysis_depth = bp["analysis_depth"]
                    if bp["engine_eval"] is not None:
                        existing.engine_eval = bp["engine_eval"]
                    if bp["good_moves"]:
                        existing.good_moves = bp["good_moves"]
                if (existing.popularity or 0) == 0 and (bp["popularity"] or 0) > 0:
                    existing.popularity = bp["popularity"]
                    existing.popularity_elo = bp["popularity_elo"]

        session.flush()

        # Moves
        u_moves_by_key: Dict[Tuple[int, str], Move] = {
            (m.from_position_id, m.uci): m for m in session.query(Move).all()
        }
        for bm in b_moves:
            from_p = u_pos_by_fen.get(bm["from_fen"])
            to_p = u_pos_by_fen.get(bm["to_fen"])
            if not from_p or not to_p:
                continue
            key = (from_p.id, bm["uci"])
            existing_m = u_moves_by_key.get(key)
            if existing_m is None:
                new_m = Move(
                    from_position_id=from_p.id,
                    to_position_id=to_p.id,
                    uci=bm["uci"],
                    san=bm["san"],
                    priority_score=bm["priority_score"],
                    nag=bm["nag"],
                )
                session.add(new_m)
                u_moves_by_key[key] = new_m
                stats["moves_added"] += 1
            else:
                if opts.annotation_policy == "use_new":
                    existing_m.nag = bm["nag"]
                elif (existing_m.nag or 0) == 0 and bm["nag"]:
                    existing_m.nag = bm["nag"]
                if (existing_m.priority_score or 0.0) == 0.0 and bm["priority_score"] > 0.0:
                    existing_m.priority_score = bm["priority_score"]

        session.flush()

        # RepertoireMoves
        u_rm_by_move_id: Dict[int, RepertoireMove] = {
            rm.move_id: rm for rm in session.query(RepertoireMove).all()
        }
        for from_fen, uci, b_lvl in b_rep_moves:
            from_p = u_pos_by_fen.get(from_fen)
            if not from_p:
                continue
            m = u_moves_by_key.get((from_p.id, uci))
            if not m:
                continue
            existing_rm = u_rm_by_move_id.get(m.id)
            if existing_rm is None:
                new_rm = RepertoireMove(move_id=m.id, level=b_lvl, is_active=True)
                session.add(new_rm)
                u_rm_by_move_id[m.id] = new_rm
                stats["repertoire_moves_added"] += 1
            else:
                if not existing_rm.is_active:
                    existing_rm.is_active = True
                    existing_rm.level = b_lvl
                    stats["repertoire_moves_added"] += 1
                elif opts.level_policy == "use_new" and existing_rm.level != b_lvl:
                    existing_rm.level = b_lvl
                    stats["levels_updated"] += 1

        # LichessData (fill missing only)
        if b_lichess:
            u_lichess_keys = {
                (r.fen, r.elo_range)
                for r in session.query(LichessData.fen, LichessData.elo_range).all()
            }
            for fen, elo_range, moves_json in b_lichess:
                if (fen, elo_range) not in u_lichess_keys:
                    session.add(
                        LichessData(fen=fen, elo_range=elo_range, moves_json=moves_json)
                    )
                    u_lichess_keys.add((fen, elo_range))

        # MovePriority (fill missing only)
        if b_move_prios:
            u_prio_keys = {
                (r.move_id, r.elo_range)
                for r in session.query(MovePriority.move_id, MovePriority.elo_range).all()
            }
            for from_fen, uci, elo_range, prio in b_move_prios:
                from_p = u_pos_by_fen.get(from_fen)
                if not from_p:
                    continue
                m = u_moves_by_key.get((from_p.id, uci))
                if not m:
                    continue
                if (m.id, elo_range) not in u_prio_keys:
                    session.add(
                        MovePriority(move_id=m.id, elo_range=elo_range, priority_score=prio)
                    )
                    u_prio_keys.add((m.id, elo_range))

        session.commit()

        # Rebuild cached variation inheritance & verify tree health
        repair_repertoire_health(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        db.engine.dispose()

    return stats


def _sync_extra_files(bundled_dir: str, user_dir: str, overwrite: bool) -> int:
    """Copies extra non-DB course files (PGNs, covers, etc.) from bundled_dir to user_dir."""
    copied = 0
    b_extras = _list_extra_files(bundled_dir)
    for rel_p, b_abs in b_extras.items():
        dest_abs = os.path.join(user_dir, *rel_p.split("/"))
        if os.path.exists(dest_abs) and not overwrite:
            continue
        os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
        shutil.copy2(b_abs, dest_abs)
        copied += 1
    return copied


def _replace_repertoire_from_bundle(diff: RepertoireDiffSummary) -> None:
    """Atomically replaces the user's repertoire DB and bundled extra files."""
    # Remove any leftover WAL/SHM sidecars before replacing the DB
    for suffix in ("-wal", "-shm"):
        sidecar = diff.user_db_path + suffix
        if os.path.exists(sidecar):
            try:
                os.remove(sidecar)
            except OSError:
                pass

    dest_dir = os.path.dirname(diff.user_db_path)
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".bundle_replace_", suffix=".db", dir=dest_dir)
    os.close(fd)
    try:
        shutil.copy2(diff.bundled_db_path, tmp_path)
        os.replace(tmp_path, diff.user_db_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    _sync_extra_files(diff.bundled_dir_path, diff.user_dir_path, overwrite=True)


def apply_bundled_repertoire_updates(
    decisions: Sequence[Tuple[RepertoireDiffSummary, str]],
    merge_options: Optional[MergeOptions] = None,
    user_dir: Optional[str] = None,
    create_backup: bool = True,
) -> dict:
    """
    Applies the user's per-course decisions ('keep', 'replace', 'merge') and records
    the handled bundled hashes in config.json so the prompt is not shown again until
    a bundled course changes.
    """
    u_dir = user_dir or get_user_dir()
    opts = merge_options or MergeOptions()
    results = {"kept": [], "replaced": [], "merged": [], "errors": {}}

    cfg = config_service.load_config(user_dir=u_dir)
    seen_hashes = cfg.get("bundled_repertoire_seen_hashes")
    if not isinstance(seen_hashes, dict):
        seen_hashes = {}

    for diff, action in decisions:
        repo_name = diff.repo_name
        try:
            if action == ACTION_REPLACE:
                if create_backup:
                    try:
                        from opening_fenix.core.services.backup_service import create_repertoire_backup
                        create_repertoire_backup(repo_name, trigger_type="pre_bundle_update")
                    except Exception as b_ex:
                        logger.warning(f"Backup before bundle replace failed for '{repo_name}': {b_ex}")
                _replace_repertoire_from_bundle(diff)
                seen_hashes[repo_name] = diff.bundled_sha256
                results["replaced"].append(repo_name)

            elif action == ACTION_MERGE:
                if create_backup:
                    try:
                        from opening_fenix.core.services.backup_service import create_repertoire_backup
                        create_repertoire_backup(repo_name, trigger_type="pre_bundle_update")
                    except Exception as b_ex:
                        logger.warning(f"Backup before bundle merge failed for '{repo_name}': {b_ex}")
                merge_repertoire_dbs(diff.user_db_path, diff.bundled_db_path, options=opts)
                _sync_extra_files(
                    diff.bundled_dir_path,
                    diff.user_dir_path,
                    overwrite=(opts.extra_files_policy == "overwrite"),
                )
                seen_hashes[repo_name] = diff.bundled_sha256
                results["merged"].append(repo_name)

            else:
                seen_hashes[repo_name] = diff.bundled_sha256
                results["kept"].append(repo_name)
        except Exception as ex:
            logger.error(f"Failed applying bundled update ({action}) for '{repo_name}': {ex}")
            results["errors"][repo_name] = str(ex)

    cfg["bundled_repertoire_seen_hashes"] = seen_hashes
    config_service.save_config(cfg, user_dir=u_dir)
    return results
