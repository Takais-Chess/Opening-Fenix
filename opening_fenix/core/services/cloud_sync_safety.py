"""
Cloud Sync user-error safety layer (PC <-> Laptop).

Protects against the classic multi-device mistakes, e.g. "laptop lid closed with the app still
open, trained on the PC meanwhile, then the laptop wakes up and pushes its stale data":

- Meaningful local-change detection (ignores cache-only writes such as stats counters / mtime touches)
- Remote-change classification for wake / focus / heartbeat checks:
    * ``remote_newer``: cloud has a newer version and this device has NO unsynced changes
    * ``diverged``:     cloud has a newer version AND this device has unsynced changes
- Interactive 3-way resolutions (merge / cloud / local) and *pending* resolutions that are applied
  at the next startup before any database is opened (used while the app is running)
- Cross-device cloud snapshot history (``backups/_cloud_history``) with restore

This module is pure core logic (no Qt widgets) and is used by ``CloudSyncService``,
``CloudSyncManager`` and the GUI dialogs.
"""
import os
import re
import shutil
import sqlite3
import hashlib
import tempfile
import threading
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from opening_fenix.core.logger import logger
from opening_fenix.core.services import cloud_sync_service as css

RESOLUTION_MERGE = "merge"
RESOLUTION_CLOUD = "cloud"
RESOLUTION_LOCAL = "local"
RESOLUTION_CHOICES = (RESOLUTION_MERGE, RESOLUTION_CLOUD, RESOLUTION_LOCAL)

CLOUD_HISTORY_DIRNAME = "_cloud_history"
CLOUD_HISTORY_KEEP = 5
PENDING_RESOLUTIONS_FILENAME = "cloud_sync_pending.json"

# Pending resolutions that must wait for a restart (DB files are locked while the app runs)
_TRANSIENT_FAILURES = ("file_locked", "pending_cloud_download", "offline")

# Cache-only columns of user_repertoire_settings that change without real training activity
_PROFILE_CACHE_COLUMNS = {"last_new_count", "last_due_count", "last_dist_json", "stats_updated_at"}

_SECTION = {"repertoire": "repertoires", "profile": "profiles"}
_PENDING_LOCK = threading.Lock()


def item_key(kind: str, name: str) -> str:
    return f"{kind}:{name}"


def _safe_component(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(text or "unknown")).strip(" .")
    return (cleaned or "unknown")[:max_len]


def _iso_from_ts(ts: Optional[float]) -> Optional[str]:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(ts).isoformat(timespec="seconds")
    except Exception:
        return None


# ─── Local content digests & change detection ─────────────────────────────────

def profile_content_digest(db_path: str) -> str:
    """
    Deterministic digest of the *meaningful* content of a profile DB:
    all training_data rows + user_repertoire_settings without cache-only columns.
    Returns "" if the DB cannot be read.
    """
    if not db_path or not os.path.isfile(db_path):
        return ""
    conn = None
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, timeout=10.0)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        h = hashlib.sha256()
        if "training_data" in tables:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(training_data)").fetchall() if r[1] != "id"]
            order = [c for c in ("repertoire_name", "fen", "move_uci") if c in cols] or cols[:1]
            if cols:
                cols_sql = ", ".join(f'"{c}"' for c in cols)
                order_sql = ", ".join(f'"{c}"' for c in order)
                h.update(("TD:" + "|".join(cols)).encode("utf-8"))
                for row in conn.execute(f"SELECT {cols_sql} FROM training_data ORDER BY {order_sql}"):
                    h.update(repr(tuple(row)).encode("utf-8"))
        if "user_repertoire_settings" in tables:
            cols = [
                r[1]
                for r in conn.execute("PRAGMA table_info(user_repertoire_settings)").fetchall()
                if r[1] not in _PROFILE_CACHE_COLUMNS
            ]
            if cols:
                cols_sql = ", ".join(f'"{c}"' for c in cols)
                order_sql = '"repertoire_name"' if "repertoire_name" in cols else f'"{cols[0]}"'
                h.update(("URS:" + "|".join(cols)).encode("utf-8"))
                for row in conn.execute(f"SELECT {cols_sql} FROM user_repertoire_settings ORDER BY {order_sql}"):
                    h.update(repr(tuple(row)).encode("utf-8"))
        return h.hexdigest()
    except Exception as e:
        logger.debug(f"CloudSyncSafety: profile digest failed for {db_path}: {e}")
        return ""
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def profile_activity_stats(db_path: str) -> Dict[str, Any]:
    """Returns {'last_review': str|None, 'reviews': int} for a profile DB (read-only)."""
    stats: Dict[str, Any] = {"last_review": None, "reviews": 0}
    if not db_path or not os.path.isfile(db_path):
        return stats
    conn = None
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, timeout=10.0)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "training_data" in tables:
            row = conn.execute(
                "SELECT MAX(last_review), COUNT(last_review) FROM training_data WHERE last_review IS NOT NULL"
            ).fetchone()
            if row:
                stats["last_review"] = str(row[0]) if row[0] else None
                stats["reviews"] = int(row[1] or 0)
    except Exception as e:
        logger.debug(f"CloudSyncSafety: activity stats failed for {db_path}: {e}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return stats


def _repo_local_db_sha(repo_dir: str, repo_name: str) -> str:
    db_path = os.path.join(repo_dir, f"{repo_name}.db")
    if not os.path.isfile(db_path):
        return ""
    tmp_dir = tempfile.mkdtemp(prefix="fenix_safety_repo_")
    try:
        snap = os.path.join(tmp_dir, f"{repo_name}.db")
        if not css.create_verified_db_snapshot(db_path, snap):
            return ""
        return css._sha256_sqlite_content(snap)
    except Exception:
        return ""
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _repo_assets_sha(repo_dir: str, repo_name: str) -> str:
    """Same assets hashing scheme as CloudSyncService._package_repertoire_to_cloud."""
    hasher = hashlib.sha256()
    found = False
    for root, dirs, files in os.walk(repo_dir):
        dirs.sort()
        is_root = root == repo_dir
        for fname in sorted(files):
            if not css._is_syncable_repo_asset(fname, repo_name=repo_name, is_root=is_root):
                continue
            full_p = os.path.join(root, fname)
            if not os.path.isfile(full_p):
                continue
            rel_p = os.path.relpath(full_p, repo_dir).replace("\\", "/")
            try:
                hasher.update(f"ASSET:{rel_p}:{css._sha256_file(full_p)}".encode("utf-8"))
                found = True
            except OSError:
                pass
    return hasher.hexdigest() if found else ""


def _profile_composite_sha(profs_dir: str, name: str) -> Tuple[str, str]:
    """Returns (composite_sha, db_sha) using the same scheme as _package_profile_to_cloud."""
    db_path = os.path.join(profs_dir, f"{name}.db")
    if not os.path.isfile(db_path):
        return "", ""
    tmp_dir = tempfile.mkdtemp(prefix="fenix_safety_prof_")
    try:
        snap = os.path.join(tmp_dir, f"{name}.db")
        if not css.create_verified_db_snapshot(db_path, snap):
            return "", ""
        db_sha = css._sha256_sqlite_content(snap)
        h = hashlib.sha256()
        h.update(f"DB:{db_sha}".encode("utf-8"))
        settings_p = os.path.join(profs_dir, f"{name}_settings.json")
        if os.path.isfile(settings_p):
            h.update(f"SETTINGS:{css._sha256_file(settings_p)}".encode("utf-8"))
        return h.hexdigest(), db_sha
    except Exception:
        return "", ""
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def local_paths(kind: str, name: str, local_dir: Optional[str] = None) -> Tuple[str, str]:
    """Returns (container_dir, db_path) for a local repertoire or profile."""
    l_dir = local_dir or css.get_local_workspace_dir()
    if kind == "repertoire":
        repo_dir = os.path.join(l_dir, "repertoires", name)
        return repo_dir, os.path.join(repo_dir, f"{name}.db")
    profs_dir = os.path.join(l_dir, "profiles")
    return profs_dir, os.path.join(profs_dir, f"{name}.db")


def local_matches_cloud_entry(kind: str, name: str, entry: Optional[dict], local_dir: Optional[str] = None) -> bool:
    """True if the local item has exactly the same content as the given cloud manifest entry."""
    if not entry:
        return False
    container, db_path = local_paths(kind, name, local_dir)
    if not os.path.isfile(db_path):
        return False
    try:
        if kind == "repertoire":
            if not entry.get("db_sha256"):
                return False
            if _repo_local_db_sha(container, name) != entry.get("db_sha256"):
                return False
            return _repo_assets_sha(container, name) == (entry.get("assets_sha256") or "")
        composite, _ = _profile_composite_sha(container, name)
        return bool(composite) and composite == entry.get("sha256")
    except Exception:
        return False


def has_meaningful_local_changes(
    kind: str,
    name: str,
    l_info: Optional[dict],
    local_dir: Optional[str] = None,
) -> bool:
    """
    True if this device changed the item since its last successful sync.
    Fast path: fingerprint (mtime/size). Slow path (only when the fingerprint moved):
    content comparison, so cache-only writes are not treated as real changes.
    """
    container, db_path = local_paths(kind, name, local_dir)
    if not os.path.isfile(db_path):
        return False
    if l_info is None:
        return True
    try:
        if kind == "repertoire":
            cur_fp = css._compute_repo_local_fingerprint(container, name)
            if cur_fp and cur_fp == l_info.get("local_fingerprint"):
                return False
            synced_db = l_info.get("synced_db_sha256")
            if synced_db and _repo_local_db_sha(container, name) == synced_db:
                if _repo_assets_sha(container, name) == (l_info.get("synced_assets_sha256") or ""):
                    return False
            return True
        cur_fp = css._compute_profile_local_fingerprint(container, name)
        if cur_fp and cur_fp == l_info.get("local_fingerprint"):
            return False
        synced_digest = l_info.get("synced_content_digest")
        if synced_digest and profile_content_digest(db_path) == synced_digest:
            return False
        return True
    except Exception as e:
        logger.debug(f"CloudSyncSafety: change detection failed for {kind} '{name}': {e}")
        return True


def cloud_snapshot_ready(cloud_sync_root: str, kind: str, entry: dict) -> bool:
    """Cheap check (existence + size) that the cloud client finished downloading the snapshot zip(s)."""
    if not cloud_sync_root or not entry:
        return False
    try:
        section = _SECTION[kind]
        rel = entry.get("snapshot_file") or f"{section}/{entry.get('name', '')}.fenixsync.zip"
        zip_path = os.path.join(cloud_sync_root, rel.replace("/", os.sep))
        if not os.path.isfile(zip_path):
            return False
        if kind == "repertoire" and int(entry.get("format_version", 1) or 1) >= 2:
            expected = entry.get("db_size_bytes")
        elif kind == "repertoire":
            expected = None
        else:
            expected = entry.get("size_bytes")
        if expected and os.path.getsize(zip_path) != int(expected):
            return False
        rel_assets = entry.get("assets_snapshot_file") if kind == "repertoire" else None
        if rel_assets:
            a_path = os.path.join(cloud_sync_root, rel_assets.replace("/", os.sep))
            if not os.path.isfile(a_path):
                return False
            a_expected = entry.get("assets_size_bytes")
            if a_expected and os.path.getsize(a_path) != int(a_expected):
                return False
        return True
    except Exception:
        return False


def _local_modified_at(kind: str, name: str, local_dir: Optional[str] = None) -> Optional[str]:
    container, db_path = local_paths(kind, name, local_dir)
    latest = 0.0
    try:
        if kind == "repertoire":
            for root, _, files in os.walk(container):
                for f in files:
                    try:
                        latest = max(latest, os.path.getmtime(os.path.join(root, f)))
                    except OSError:
                        pass
        else:
            for p in (db_path, db_path + "-wal", os.path.join(container, f"{name}_settings.json")):
                if os.path.isfile(p):
                    latest = max(latest, os.path.getmtime(p))
    except Exception:
        pass
    return _iso_from_ts(latest)


def _cloud_profile_stats(cloud_sync_root: str, name: str, entry: dict) -> Dict[str, Any]:
    rel = entry.get("snapshot_file") or f"profiles/{name}.fenixsync.zip"
    zip_path = os.path.join(cloud_sync_root, rel.replace("/", os.sep))
    if not os.path.isfile(zip_path):
        return {"last_review": None, "reviews": 0}
    tmp_dir = tempfile.mkdtemp(prefix="fenix_safety_cstats_")
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            member = f"{name}.db"
            if member not in zf.namelist():
                return {"last_review": None, "reviews": 0}
            zf.extract(member, tmp_dir)
        return profile_activity_stats(os.path.join(tmp_dir, f"{name}.db"))
    except Exception:
        return {"last_review": None, "reviews": 0}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _extract_db_from_zip(cloud_sync_root: str, rel_path: str, db_filename: str, tmp_dir: str) -> Optional[str]:
    """Extracts a single SQLite DB file from a cloud sync zip into tmp_dir. Returns path or None."""
    zip_path = os.path.join(cloud_sync_root, rel_path.replace("/", os.sep))
    if not os.path.isfile(zip_path):
        return None
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            member = db_filename if db_filename in names else next(
                (n for n in names if os.path.basename(n) == db_filename), None
            )
            if not member:
                return None
            extracted = zf.extract(member, tmp_dir)
            return extracted if os.path.isfile(extracted) else None
    except Exception as e:
        logger.debug(f"CloudSyncSafety: failed extracting {db_filename} from {zip_path}: {e}")
        return None


def _read_profile_review_map(db_path: str) -> Optional[Dict[Tuple[str, str, str], str]]:
    """Reads {(repertoire_name, fen, move_uci): last_review_str} read-only from a profile DB."""
    if not db_path or not os.path.isfile(db_path):
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, timeout=10.0)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "training_data" not in tables:
            return None
        out: Dict[Tuple[str, str, str], str] = {}
        for rep, fen, uci, last_rev in conn.execute(
            "SELECT repertoire_name, fen, move_uci, last_review FROM training_data"
        ):
            out[(str(rep or ""), str(fen or ""), str(uci or ""))] = str(last_rev or "")
        return out
    except Exception as e:
        logger.debug(f"CloudSyncSafety: profile review map failed for {db_path}: {e}")
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def compute_profile_diff_summary(local_db: str, cloud_db: str) -> Optional[Dict[str, Any]]:
    """Read-only diff summary between local and cloud profile DBs."""
    local_map = _read_profile_review_map(local_db)
    cloud_map = _read_profile_review_map(cloud_db)
    if local_map is None or cloud_map is None:
        return None
    only_cloud = 0
    only_local = 0
    newer_cloud = 0
    newer_local = 0
    all_keys = set(local_map.keys()) | set(cloud_map.keys())
    for k in all_keys:
        in_l = k in local_map
        in_c = k in cloud_map
        if in_c and not in_l:
            only_cloud += 1
        elif in_l and not in_c:
            only_local += 1
        else:
            lr = local_map[k]
            cr = cloud_map[k]
            if cr and (not lr or cr > lr):
                newer_cloud += 1
            elif lr and (not cr or lr > cr):
                newer_local += 1
    l_stats = profile_activity_stats(local_db)
    c_stats = profile_activity_stats(cloud_db)
    return {
        "kind": "profile",
        "local_reviews": l_stats["reviews"],
        "cloud_reviews": c_stats["reviews"],
        "local_last_review": l_stats["last_review"],
        "cloud_last_review": c_stats["last_review"],
        "only_in_cloud": only_cloud,
        "only_in_local": only_local,
        "newer_in_cloud": newer_cloud,
        "newer_in_local": newer_local,
    }


def _read_repertoire_snapshot(db_path: str) -> Optional[Dict[str, Any]]:
    """Reads canonical repertoire moves { (fen, uci): level } and comments { fen: comment } read-only."""
    if not db_path or not os.path.isfile(db_path):
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, timeout=10.0)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "positions" not in tables:
            return None
        comments: Dict[str, str] = {}
        pos_levels: Dict[str, int] = {}
        pcols = {r[1] for r in conn.execute("PRAGMA table_info(positions)").fetchall()}
        if "comment" in pcols and "level" in pcols:
            for fen, comm, lvl in conn.execute("SELECT fen, comment, level FROM positions"):
                f = str(fen or "")
                comments[f] = str(comm or "")
                pos_levels[f] = int(lvl or 0)
        elif "comment" in pcols:
            for fen, comm in conn.execute("SELECT fen, comment FROM positions"):
                comments[str(fen or "")] = str(comm or "")

        moves: Dict[Tuple[str, str], int] = {}
        if "moves" in tables and "repertoire_moves" in tables:
            rows = conn.execute(
                """
                SELECT p.fen, m.uci, rm.level
                FROM repertoire_moves rm
                JOIN moves m ON m.id = rm.move_id
                JOIN positions p ON p.id = m.from_position_id
                WHERE rm.is_active = 1
                """
            ).fetchall()
            for fen, uci, lvl in rows:
                moves[(str(fen or ""), str(uci or ""))] = int(lvl or 1)
            return {"mode": "moves", "moves": moves, "comments": comments, "positions_count": len(comments)}
        return {"mode": "positions", "moves": moves, "comments": comments, "pos_levels": pos_levels, "positions_count": len(comments)}
    except Exception as e:
        logger.debug(f"CloudSyncSafety: repertoire snapshot read failed for {db_path}: {e}")
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def compute_repertoire_diff_summary(local_db: str, cloud_db: str) -> Optional[Dict[str, Any]]:
    """Read-only diff summary between local and cloud repertoire DBs."""
    local_snap = _read_repertoire_snapshot(local_db)
    cloud_snap = _read_repertoire_snapshot(cloud_db)
    if local_snap is None or cloud_snap is None:
        return None

    local_comm = local_snap["comments"]
    cloud_comm = cloud_snap["comments"]
    comment_diffs = sum(
        1 for fen in (set(local_comm.keys()) & set(cloud_comm.keys()))
        if local_comm[fen] != cloud_comm[fen]
    )

    if local_snap["mode"] == "moves" and cloud_snap["mode"] == "moves":
        lm = local_snap["moves"]
        cm = cloud_snap["moves"]
        l_keys = set(lm.keys())
        c_keys = set(cm.keys())
        only_cloud = len(c_keys - l_keys)
        only_local = len(l_keys - c_keys)
        level_diffs = sum(1 for k in (l_keys & c_keys) if lm[k] != cm[k])
        return {
            "kind": "repertoire",
            "mode": "moves",
            "local_moves": len(lm),
            "cloud_moves": len(cm),
            "only_in_cloud": only_cloud,
            "only_in_local": only_local,
            "level_diffs": level_diffs,
            "comment_diffs": comment_diffs,
        }

    # Minimal/legacy fallback using positions table
    l_fens = set(local_comm.keys())
    c_fens = set(cloud_comm.keys())
    ll = local_snap.get("pos_levels") or {}
    cl = cloud_snap.get("pos_levels") or {}
    level_diffs = sum(1 for f in (l_fens & c_fens) if ll.get(f) != cl.get(f))
    return {
        "kind": "repertoire",
        "mode": "positions",
        "local_moves": len(l_fens),
        "cloud_moves": len(c_fens),
        "only_in_cloud": len(c_fens - l_fens),
        "only_in_local": len(l_fens - c_fens),
        "level_diffs": level_diffs,
        "comment_diffs": comment_diffs,
    }


def build_item(
    kind: str,
    name: str,
    entry: Optional[dict],
    local_exists: bool,
    local_changed: bool,
    local_dir: Optional[str] = None,
    cloud_sync_root: Optional[str] = None,
    with_details: bool = False,
) -> Dict[str, Any]:
    """Builds a UI-ready description of a remote-newer / diverged item."""
    entry = entry or {}
    item: Dict[str, Any] = {
        "kind": kind,
        "name": name,
        "key": item_key(kind, name),
        "cloud_sha": entry.get("sha256"),
        "cloud_updated_by": entry.get("updated_by") or "?",
        "cloud_updated_at": entry.get("updated_at"),
        "local_device": css.get_device_name(),
        "local_exists": bool(local_exists),
        "local_changed": bool(local_changed),
        "local_modified_at": _local_modified_at(kind, name, local_dir) if local_exists else None,
    }
    if with_details:
        _, db_path = local_paths(kind, name, local_dir)
        if kind == "profile":
            item["local_stats"] = profile_activity_stats(db_path) if local_exists else {"last_review": None, "reviews": 0}
            if cloud_sync_root and entry:
                rel = entry.get("snapshot_file") or f"profiles/{name}.fenixsync.zip"
                tmp_dir = tempfile.mkdtemp(prefix="fenix_safety_pdiff_")
                try:
                    c_db = _extract_db_from_zip(cloud_sync_root, rel, f"{name}.db", tmp_dir)
                    if c_db:
                        item["cloud_stats"] = profile_activity_stats(c_db)
                        if local_exists:
                            diff = compute_profile_diff_summary(db_path, c_db)
                            if diff:
                                item["diff_summary"] = diff
                    else:
                        item["cloud_stats"] = {"last_review": None, "reviews": 0}
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
        elif kind == "repertoire" and local_exists and cloud_sync_root and entry:
            rel = entry.get("snapshot_file") or f"repertoires/{name}.fenixsync.zip"
            tmp_dir = tempfile.mkdtemp(prefix="fenix_safety_rdiff_")
            try:
                c_db = _extract_db_from_zip(cloud_sync_root, rel, f"{name}.db", tmp_dir)
                if c_db:
                    diff = compute_repertoire_diff_summary(db_path, c_db)
                    if diff:
                        item["diff_summary"] = diff
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
    return item


# ─── Remote change classification (wake / focus / heartbeat checks) ──────────

def classify_remote_changes(cloud_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    Read-only comparison of the cloud manifest with this device's last synced state.
    Never writes anything. Returns {'remote_newer': [...], 'diverged': [...], 'generation': int}.
    """
    result: Dict[str, Any] = {"remote_newer": [], "diverged": [], "generation": 0}
    c_dir = cloud_dir or css.CloudSyncService.get_cloud_dir()
    if not c_dir:
        return result
    sync_root = os.path.join(c_dir, css.CLOUD_SYNC_SUBDIR)
    if not os.path.isfile(os.path.join(sync_root, css.SYNC_MANIFEST_FILENAME)):
        return result
    local_dir = css.get_local_workspace_dir()
    manifest = css.CloudSyncService.load_manifest(c_dir)
    local_state = css.CloudSyncService.load_local_state(local_dir, c_dir)
    pending = set(get_pending_resolutions(local_dir).keys())
    excluded = set(css.CloudSyncService.get_excluded_repertoires())
    result["generation"] = int(manifest.get("generation") or 0)

    for kind, section in (("repertoire", "repertoires"), ("profile", "profiles")):
        for name, entry in list((manifest.get(section) or {}).items()):
            if kind == "repertoire" and name in excluded:
                continue
            key = item_key(kind, name)
            if key in pending:
                continue
            cloud_sha = entry.get("sha256")
            if not cloud_sha:
                continue
            l_info = (local_state.get(section) or {}).get(name)
            if l_info and l_info.get("synced_snapshot_sha256") == cloud_sha:
                continue
            if not cloud_snapshot_ready(sync_root, kind, entry):
                continue  # Cloud client is still downloading -> check again later
            _, db_path = local_paths(kind, name, local_dir)
            local_exists = os.path.isfile(db_path)
            if local_exists and l_info is None and local_matches_cloud_entry(kind, name, entry, local_dir):
                continue
            local_changed = local_exists and has_meaningful_local_changes(kind, name, l_info, local_dir)
            item = build_item(
                kind, name, entry, local_exists, local_changed,
                local_dir=local_dir, cloud_sync_root=sync_root, with_details=local_changed,
            )
            (result["diverged"] if local_changed else result["remote_newer"]).append(item)
    return result


# ─── Pending resolutions (applied at startup before DBs are opened) ──────────

def _pending_path(local_dir: Optional[str] = None) -> str:
    l_dir = local_dir or css.get_local_workspace_dir()
    os.makedirs(l_dir, exist_ok=True)
    return os.path.join(l_dir, PENDING_RESOLUTIONS_FILENAME)


def get_pending_resolutions(local_dir: Optional[str] = None) -> Dict[str, dict]:
    data = css._read_json_safe(_pending_path(local_dir))
    pend = data.get("pending") if isinstance(data, dict) else None
    return dict(pend) if isinstance(pend, dict) else {}


def _save_pending(pending: Dict[str, dict], local_dir: Optional[str] = None) -> None:
    path = _pending_path(local_dir)
    if not pending:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        return
    css._atomic_write_json(path, {"pending": pending})


def queue_pending_resolution(kind: str, name: str, choice: str, cloud_sha: Optional[str] = None) -> None:
    if choice not in RESOLUTION_CHOICES:
        raise ValueError(f"Invalid resolution choice: {choice}")
    with _PENDING_LOCK:
        pend = get_pending_resolutions()
        pend[item_key(kind, name)] = {
            "kind": kind,
            "name": name,
            "choice": choice,
            "cloud_sha": cloud_sha,
            "queued_at": css._now_iso(),
            "attempts": 0,
        }
        _save_pending(pend)
    logger.info(f"CloudSyncSafety: Queued '{choice}' resolution for {kind} '{name}' (applied at next start).")


def clear_pending_resolution(kind: str, name: str) -> None:
    with _PENDING_LOCK:
        pend = get_pending_resolutions()
        if pend.pop(item_key(kind, name), None) is not None:
            _save_pending(pend)


def apply_pending_resolutions() -> List[Dict[str, Any]]:
    """Applies queued resolutions. Must be called at startup BEFORE any repertoire/profile DB is opened."""
    results: List[Dict[str, Any]] = []
    pend = get_pending_resolutions()
    if not pend or not css.CloudSyncService.is_enabled():
        return results
    manifest = css.CloudSyncService.load_manifest()
    for key, info in list(pend.items()):
        kind = info.get("kind")
        name = info.get("name")
        choice = info.get("choice")
        if kind not in _SECTION or not name or choice not in RESOLUTION_CHOICES:
            clear_pending_resolution(str(kind), str(name))
            continue
        cur_entry = (manifest.get(_SECTION[kind]) or {}).get(name) or {}
        if choice == RESOLUTION_LOCAL and info.get("cloud_sha") and cur_entry.get("sha256") != info.get("cloud_sha"):
            # Another device pushed again after the decision -> ask again instead of overwriting
            clear_pending_resolution(kind, name)
            results.append({"kind": kind, "name": name, "choice": choice, "ok": False, "reason": "cloud_changed_again"})
            continue
        ok, reason = resolve_diverged_item(kind, name, choice)
        if ok or reason not in _TRANSIENT_FAILURES or int(info.get("attempts", 0)) >= 4:
            clear_pending_resolution(kind, name)
        else:
            with _PENDING_LOCK:
                p2 = get_pending_resolutions()
                if key in p2:
                    p2[key]["attempts"] = int(p2[key].get("attempts", 0)) + 1
                    _save_pending(p2)
        results.append({"kind": kind, "name": name, "choice": choice, "ok": ok, "reason": reason})
        logger.info(f"CloudSyncSafety: Applied pending '{choice}' for {kind} '{name}': ok={ok} {reason}")
    return results


def resolve_diverged_item(kind: str, name: str, choice: str) -> Tuple[bool, str]:
    """
    Resolves a diverged item. All options create safety backups first:
      - merge: (profiles only) lossless SQLite merge of local + cloud, then upload the merged result
      - cloud: keep the cloud version (local backup is created), download it
      - local: keep this device's version (cloud snapshot is archived to _cloud_history), upload it
    """
    if kind not in _SECTION:
        return False, "invalid_kind"
    if choice not in RESOLUTION_CHOICES:
        return False, "invalid_choice"
    if not css.CloudSyncService.is_enabled():
        return False, "offline"
    svc = css.CloudSyncService
    cloud_dir = svc.get_cloud_dir()
    manifest = svc.load_manifest(cloud_dir)
    entry = (manifest.get(_SECTION[kind]) or {}).get(name)

    if choice == RESOLUTION_CLOUD:
        if not entry:
            return False, "not_in_cloud"
        ok, reason = svc.force_pull_item(kind, name)
    elif choice == RESOLUTION_LOCAL:
        ok, reason = svc.force_push_item(kind, name)
    else:
        if kind != "profile":
            return False, "merge_not_supported"
        if not entry:
            ok, reason = svc.force_push_item(kind, name)
        else:
            with css._SYNC_LOCK:
                local_dir = css.get_local_workspace_dir()
                profs_dir = os.path.join(local_dir, "profiles")
                svc.create_profile_backup(name, trigger_type="pre_merge", local_profiles_dir=profs_dir)
                sync_root = svc.get_cloud_sync_root(cloud_dir)
                ok, reason, _ = svc._extract_profile_from_cloud(
                    sync_root, name, entry, profs_dir, merge_with_local=True
                )
            if ok:
                ok, reason = svc.force_push_item(kind, name)
    if ok:
        clear_pending_resolution(kind, name)
        return True, ""
    return False, str(reason or "failed")


# ─── Cross-device cloud snapshot history (undo for overwrites) ───────────────

def _history_root(cloud_dir: str, kind: str, name: str) -> str:
    return os.path.join(cloud_dir, "backups", CLOUD_HISTORY_DIRNAME, _SECTION[kind], _safe_component(name, 80))


def _entry_files(kind: str, name: str, entry: dict) -> List[str]:
    rels = [entry.get("snapshot_file") or f"{_SECTION[kind]}/{name}.fenixsync.zip"]
    if kind == "repertoire" and entry.get("assets_snapshot_file"):
        rels.append(entry["assets_snapshot_file"])
    return rels


def list_cloud_history(kind: str, name: str, cloud_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    c_dir = cloud_dir or css.CloudSyncService.get_cloud_dir()
    if not c_dir or kind not in _SECTION:
        return []
    root = _history_root(c_dir, kind, name)
    if not os.path.isdir(root):
        return []
    out: List[Dict[str, Any]] = []
    for d in sorted(os.listdir(root), reverse=True):
        meta_p = os.path.join(root, d, "entry.json")
        meta = css._read_json_safe(meta_p)
        if not meta or not isinstance(meta.get("entry"), dict):
            continue
        entry = meta["entry"]
        out.append({
            "path": os.path.join(root, d),
            "archived_at": meta.get("archived_at"),
            "archived_by": meta.get("archived_by"),
            "reason": meta.get("reason"),
            "updated_by": entry.get("updated_by"),
            "updated_at": entry.get("updated_at"),
            "sha256": entry.get("sha256"),
        })
    return out


def archive_cloud_snapshot(
    cloud_dir: str,
    kind: str,
    name: str,
    entry: Optional[dict],
    reason: str = "overwrite",
) -> Optional[str]:
    """Copies the current cloud snapshot zip(s) of an item into backups/_cloud_history (keeps last 5)."""
    if not cloud_dir or not entry or kind not in _SECTION:
        return None
    try:
        sync_root = os.path.join(cloud_dir, css.CLOUD_SYNC_SUBDIR)
        rels = _entry_files(kind, name, entry)
        srcs = [(rel, os.path.join(sync_root, rel.replace("/", os.sep))) for rel in rels]
        if not os.path.isfile(srcs[0][1]):
            return None
        existing = list_cloud_history(kind, name, cloud_dir)
        if existing and existing[0].get("sha256") and existing[0]["sha256"] == entry.get("sha256"):
            return existing[0]["path"]  # Same version already archived

        root = _history_root(cloud_dir, kind, name)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dst_dir = os.path.join(root, f"{ts}__{_safe_component(entry.get('updated_by'))}")
        os.makedirs(dst_dir, exist_ok=True)
        for _, src in srcs:
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(dst_dir, os.path.basename(src)))
        css._atomic_write_json(os.path.join(dst_dir, "entry.json"), {
            "kind": kind,
            "name": name,
            "entry": entry,
            "archived_at": css._now_iso(),
            "archived_by": css.get_device_name(),
            "reason": reason,
        })
        # Retention
        dirs = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
        for old in dirs[:-CLOUD_HISTORY_KEEP]:
            shutil.rmtree(os.path.join(root, old), ignore_errors=True)
        return dst_dir
    except Exception as e:
        logger.warning(f"CloudSyncSafety: Could not archive cloud snapshot for {kind} '{name}': {e}")
        return None


def restore_cloud_history(kind: str, name: str, history_path: str) -> Tuple[bool, str]:
    """
    Makes an archived cloud snapshot the current cloud version again (the current cloud version
    is archived first). The local copy is updated afterwards via a normal 'cloud' resolution.
    """
    if kind not in _SECTION:
        return False, "invalid_kind"
    svc = css.CloudSyncService
    cloud_dir = svc.get_cloud_dir()
    if not cloud_dir:
        return False, "offline"
    meta = css._read_json_safe(os.path.join(history_path or "", "entry.json"))
    entry = meta.get("entry") if isinstance(meta, dict) else None
    if not isinstance(entry, dict):
        return False, "history_missing"
    with css._SYNC_LOCK:
        sync_root = svc.get_cloud_sync_root(cloud_dir)
        if not sync_root:
            return False, "offline"
        rels = _entry_files(kind, name, entry)
        for rel in rels:
            if not os.path.isfile(os.path.join(history_path, os.path.basename(rel.replace("/", os.sep)))):
                return False, "history_incomplete"
        manifest = svc.load_manifest(cloud_dir)
        section = _SECTION[kind]
        current = (manifest.get(section) or {}).get(name)
        if current:
            archive_cloud_snapshot(cloud_dir, kind, name, current, reason="pre_history_restore")
        for rel in rels:
            src = os.path.join(history_path, os.path.basename(rel.replace("/", os.sep)))
            dst = os.path.join(sync_root, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = css._unique_tmp_path(dst)
            shutil.copy2(src, tmp)
            css._safe_replace(tmp, dst)
        new_entry = dict(entry)
        new_entry["updated_at"] = css._now_iso()
        new_entry["updated_by"] = css.get_device_name()
        new_entry["restored_from_history"] = meta.get("archived_at")
        manifest.setdefault(section, {})[name] = new_entry
        manifest.setdefault(f"deleted_{section}", {}).pop(name, None)
        svc.save_manifest(manifest, cloud_dir)
    return True, ""
