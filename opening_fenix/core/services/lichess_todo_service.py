import copy
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from opening_fenix.core import config_service
from opening_fenix.core.logger import logger
from opening_fenix.core.utils import get_repertoire_db_path, parse_elo_list

LICHESS_TODO_KEY = "lichess_import_todo"
LICHESS_TODO_AUTOSTART_KEY = "lichess_todo_autostart"

_TODO_LOCK = threading.RLock()
_STARTUP_AUTOSTART_RAN = False


def normalize_elo_category(elo_category: Any) -> str:
    """Normalizes an Elo category input into a comma-separated string, preserving the first valid key as primary."""
    if isinstance(elo_category, (list, tuple)):
        requested = [str(e).strip().lower() for e in elo_category if str(e).strip()]
    elif isinstance(elo_category, str):
        requested = [p.strip().lower() for p in elo_category.split(",") if p.strip()]
    else:
        requested = []

    parsed = parse_elo_list(requested)
    if not parsed:
        return "high"

    primary = next((e for e in requested if e in parsed), parsed[0])
    ordered = [primary] + [e for e in parsed if e != primary]
    return ",".join(ordered)


def _sanitize_todo_item(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    repo_name = str(raw.get("repo_name") or "").strip()
    if not repo_name:
        return None

    item_id = str(raw.get("id") or "").strip() or uuid.uuid4().hex
    elo_category = normalize_elo_category(raw.get("elo_category", "high"))
    reuse_raw = raw.get("reuse_other_courses", True)
    reuse_other_courses = bool(reuse_raw)

    age_raw = raw.get("max_data_age_days", 180)
    if age_raw is None:
        max_data_age_days = 9999
    else:
        try:
            max_data_age_days = int(age_raw)
            if max_data_age_days <= 0:
                max_data_age_days = 9999
        except (TypeError, ValueError):
            max_data_age_days = 180

    added_raw = raw.get("added_at", 0.0)
    try:
        added_at = float(added_raw)
    except (TypeError, ValueError):
        added_at = 0.0

    return {
        "id": item_id,
        "repo_name": repo_name,
        "elo_category": elo_category,
        "reuse_other_courses": reuse_other_courses,
        "max_data_age_days": max_data_age_days,
        "added_at": added_at,
    }


def _notify_todo_updated() -> None:
    """Safely emits todo_list_updated on BackgroundTaskManager only if already instantiated."""
    try:
        from opening_fenix.core.services.task_manager_service import BackgroundTaskManager

        inst = BackgroundTaskManager._instance
        if inst is None:
            return
        try:
            from PyQt6 import sip

            if sip.isdeleted(inst):
                return
        except Exception:
            pass
        inst.notify_todo_list_updated()
    except Exception:
        pass


def get_todo_items(user_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Returns sanitized deep copies of persisted Lichess import To-Do items."""
    with _TODO_LOCK:
        cfg = config_service.load_config(user_dir=user_dir)
        raw_items = cfg.get(LICHESS_TODO_KEY)
        if not isinstance(raw_items, list):
            return []
        result: List[Dict[str, Any]] = []
        for entry in raw_items:
            sanitized = _sanitize_todo_item(entry)
            if sanitized is not None:
                result.append(sanitized)
        return copy.deepcopy(result)


def is_autostart_enabled(user_dir: Optional[str] = None) -> bool:
    """Returns True if Lichess To-Do items should auto-start on application launch."""
    with _TODO_LOCK:
        cfg = config_service.load_config(user_dir=user_dir)
        return bool(cfg.get(LICHESS_TODO_AUTOSTART_KEY, True))


def set_autostart_enabled(enabled: bool, user_dir: Optional[str] = None) -> None:
    """Persists the Lichess To-Do autostart toggle and notifies listeners."""
    with _TODO_LOCK:
        config_service.update_config(
            {LICHESS_TODO_AUTOSTART_KEY: bool(enabled)},
            user_dir=user_dir,
        )
    _notify_todo_updated()


def _save_todo_items(items: List[Dict[str, Any]], user_dir: Optional[str] = None) -> None:
    config_service.update_config({LICHESS_TODO_KEY: items}, user_dir=user_dir)


def add_todo_item(
    repo_name: str,
    elo_category: Any = "high",
    reuse_other_courses: bool = True,
    max_data_age_days: Optional[int] = 180,
    user_dir: Optional[str] = None,
) -> Tuple[Dict[str, Any], bool]:
    """Adds a repo to the Lichess import To-Do list, or updates it in place if already present."""
    clean_name = str(repo_name or "").strip()
    if not clean_name:
        raise ValueError("repo_name must not be empty")

    norm_elo = normalize_elo_category(elo_category)
    reuse = bool(reuse_other_courses)
    age = 9999 if max_data_age_days is None else int(max_data_age_days)
    if age <= 0:
        age = 9999

    with _TODO_LOCK:
        items = get_todo_items(user_dir=user_dir)
        for existing in items:
            if existing["repo_name"] == clean_name:
                existing["elo_category"] = norm_elo
                existing["reuse_other_courses"] = reuse
                existing["max_data_age_days"] = age
                _save_todo_items(items, user_dir=user_dir)
                result = copy.deepcopy(existing)
                created = False
                break
        else:
            new_item: Dict[str, Any] = {
                "id": uuid.uuid4().hex,
                "repo_name": clean_name,
                "elo_category": norm_elo,
                "reuse_other_courses": reuse,
                "max_data_age_days": age,
                "added_at": time.time(),
            }
            items.append(new_item)
            _save_todo_items(items, user_dir=user_dir)
            result = copy.deepcopy(new_item)
            created = True

    _notify_todo_updated()
    return result, created


def remove_todo_item(
    item_id: Optional[str] = None,
    repo_name: Optional[str] = None,
    user_dir: Optional[str] = None,
) -> bool:
    """Removes matching item(s) by id or repo_name. Returns True if anything was removed."""
    if not item_id and not repo_name:
        return False

    with _TODO_LOCK:
        items = get_todo_items(user_dir=user_dir)
        new_items = [
            it for it in items
            if not (
                (item_id and it["id"] == item_id)
                or (repo_name and it["repo_name"] == repo_name)
            )
        ]
        if len(new_items) == len(items):
            return False
        _save_todo_items(new_items, user_dir=user_dir)

    _notify_todo_updated()
    return True


def move_todo_item(item_id: str, delta: int, user_dir: Optional[str] = None) -> bool:
    """Moves a To-Do item up (delta < 0) or down (delta > 0). Returns True if moved."""
    if not item_id or delta == 0:
        return False

    with _TODO_LOCK:
        items = get_todo_items(user_dir=user_dir)
        idx = next((i for i, it in enumerate(items) if it["id"] == item_id), None)
        if idx is None:
            return False
        new_idx = idx + int(delta)
        if new_idx < 0 or new_idx >= len(items):
            return False
        items[idx], items[new_idx] = items[new_idx], items[idx]
        _save_todo_items(items, user_dir=user_dir)

    _notify_todo_updated()
    return True


def clear_todo_items(user_dir: Optional[str] = None) -> int:
    """Clears all To-Do items. Returns the count removed."""
    with _TODO_LOCK:
        items = get_todo_items(user_dir=user_dir)
        count = len(items)
        if count == 0:
            return 0
        _save_todo_items([], user_dir=user_dir)

    _notify_todo_updated()
    return count


def rename_repo_in_todo(old_name: str, new_name: str, user_dir: Optional[str] = None) -> bool:
    """Updates repo_name references in the To-Do list when a repertoire is renamed."""
    old_clean = str(old_name or "").strip()
    new_clean = str(new_name or "").strip()
    if not old_clean or not new_clean or old_clean == new_clean:
        return False

    with _TODO_LOCK:
        items = get_todo_items(user_dir=user_dir)
        has_old = any(it["repo_name"] == old_clean for it in items)
        if not has_old:
            return False
        has_new = any(it["repo_name"] == new_clean for it in items)
        new_items: List[Dict[str, Any]] = []
        for it in items:
            if it["repo_name"] == old_clean:
                if has_new:
                    continue
                it["repo_name"] = new_clean
                has_new = True
            new_items.append(it)
        _save_todo_items(new_items, user_dir=user_dir)

    _notify_todo_updated()
    return True


def _elo_set(elo_value: Any) -> set:
    if isinstance(elo_value, (list, tuple, set)):
        raw = [str(e).strip().lower() for e in elo_value if str(e).strip()]
    elif isinstance(elo_value, str):
        raw = [p.strip().lower() for p in elo_value.split(",") if p.strip()]
    else:
        raw = []
    return set(parse_elo_list(raw))


def remove_completed_todo_for_job(
    repo_name: str,
    elo_category: Any = "",
    todo_item_id: Optional[str] = None,
    user_dir: Optional[str] = None,
) -> bool:
    """Removes a To-Do item if matched by id or if the completed job covered all of its requested Elo ranges."""
    clean_name = str(repo_name or "").strip()
    job_elos = _elo_set(elo_category)

    with _TODO_LOCK:
        items = get_todo_items(user_dir=user_dir)
        if not items:
            return False
        new_items: List[Dict[str, Any]] = []
        removed = False
        for it in items:
            match_id = bool(todo_item_id and it["id"] == todo_item_id)
            item_elos = _elo_set(it.get("elo_category", ""))
            match_repo_elos = bool(
                clean_name
                and it["repo_name"] == clean_name
                and item_elos
                and job_elos.issuperset(item_elos)
            )
            if match_id or match_repo_elos:
                removed = True
            else:
                new_items.append(it)
        if not removed:
            return False
        _save_todo_items(new_items, user_dir=user_dir)

    _notify_todo_updated()
    return True


def _repo_db_exists(repo_name: str, user_dir: Optional[str] = None) -> bool:
    if user_dir is not None:
        db_path = os.path.join(user_dir, "repertoires", repo_name, f"{repo_name}.db")
    else:
        db_path = get_repertoire_db_path(repo_name)
    return os.path.exists(db_path)


def enqueue_pending_todos(
    task_manager=None,
    *,
    autostart_only: bool = False,
    prune_missing: bool = False,
    check_db_exists: bool = True,
    user_dir: Optional[str] = None,
) -> List[Any]:
    """Enqueues eligible pending Lichess To-Do items into the BackgroundTaskManager."""
    if autostart_only and not is_autostart_enabled(user_dir=user_dir):
        return []

    items = get_todo_items(user_dir=user_dir)
    if not items:
        return []

    eligible: List[Dict[str, Any]] = []
    missing_ids: List[str] = []
    for it in items:
        if check_db_exists and not _repo_db_exists(it["repo_name"], user_dir=user_dir):
            missing_ids.append(it["id"])
            continue
        eligible.append(it)

    if prune_missing and missing_ids:
        for mid in missing_ids:
            remove_todo_item(item_id=mid, user_dir=user_dir)
        logger.info(f"[LichessTodo] Pruned {len(missing_ids)} missing repertoire(s) from To-Do list.")

    if not eligible:
        return []

    from opening_fenix.core.services.task_manager_service import (
        JobStatus,
        JobType,
        LichessJob,
        get_task_manager,
    )

    tm = task_manager if task_manager is not None else get_task_manager()

    active_repos = set()
    active_ids = set()
    curr = tm.get_current_job()
    if curr is not None and curr.status == JobStatus.RUNNING and curr.job_type in (JobType.LICHESS, JobType.COMBINED):
        active_repos.add(curr.repo_name)
        tid = getattr(curr, "todo_item_id", None)
        if tid:
            active_ids.add(tid)

    for qj in tm.get_queue():
        if qj.job_type in (JobType.LICHESS, JobType.COMBINED):
            active_repos.add(qj.repo_name)
            tid = getattr(qj, "todo_item_id", None)
            if tid:
                active_ids.add(tid)

    enqueued: List[Any] = []
    for it in eligible:
        if it["id"] in active_ids or it["repo_name"] in active_repos:
            continue
        job = LichessJob(
            repo_name=it["repo_name"],
            elo_category=it["elo_category"],
            reuse_other_courses=it["reuse_other_courses"],
            max_data_age_days=it["max_data_age_days"],
            todo_item_id=it["id"],
        )
        tm.enqueue(job)
        active_repos.add(it["repo_name"])
        active_ids.add(it["id"])
        enqueued.append(job)

    if enqueued:
        logger.info(f"[LichessTodo] Enqueued {len(enqueued)} Lichess import job(s) from To-Do list.")
    return enqueued


def trigger_startup_autostart(task_manager=None, user_dir: Optional[str] = None) -> List[Any]:
    """Runs Lichess To-Do autostart once per process lifetime."""
    global _STARTUP_AUTOSTART_RAN
    with _TODO_LOCK:
        if _STARTUP_AUTOSTART_RAN:
            return []
        _STARTUP_AUTOSTART_RAN = True
    return enqueue_pending_todos(
        task_manager=task_manager,
        autostart_only=True,
        prune_missing=True,
        user_dir=user_dir,
    )


def reset_startup_autostart_flag() -> None:
    """Resets the one-shot startup autostart flag (intended for tests)."""
    global _STARTUP_AUTOSTART_RAN
    with _TODO_LOCK:
        _STARTUP_AUTOSTART_RAN = False
