"""Pure domain helpers for deciding when and how to collapse Trainer comments."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from opening_fenix.core.utils import matches_variation_name

_VARIATION_PRECEDENCE = (
    "cached_v3",
    "variation_3",
    "cached_v2",
    "variation_2",
    "cached_v1",
    "variation_1",
)

_ALL_VARIATION_FIELDS = (
    "variation_1",
    "variation_2",
    "variation_3",
    "cached_v1",
    "cached_v2",
    "cached_v3",
)


def _get_item_variation_name(item: Dict[str, Any]) -> Optional[str]:
    """Returns the most specific non-empty variation label stored on a history item."""
    for field in _VARIATION_PRECEDENCE:
        val = item.get(field)
        if val and str(val).strip():
            return str(val).strip()
    return None


def _item_has_variation(item: Dict[str, Any], target_name: str) -> bool:
    """Checks whether a history item carries the target variation name (raw or multilingual JSON)."""
    target = str(target_name).strip()
    if not target:
        return False
    for field in _ALL_VARIATION_FIELDS:
        val = item.get(field)
        if not val:
            continue
        val_s = str(val).strip()
        if val_s == target or matches_variation_name(val_s, target):
            return True
    return False


def find_variation_entry_index(hist: List[Dict[str, Any]]) -> Optional[int]:
    """
    Returns the earliest history index where the current line's most specific
    variation name appears.

    Any move with index < entry_idx is considered "before the variation name"
    (e.g. if 1... c6 carries variation_1="Caro-Kann" and 3. e5 introduces
    variation_2="Advance", entry_idx is the index of 3. e5 so 1... c6 counts
    as before the variation name).
    """
    if not hist:
        return None

    target_var: Optional[str] = None
    for item in reversed(hist):
        target_var = _get_item_variation_name(item)
        if target_var:
            break

    if not target_var:
        return None

    for idx, item in enumerate(hist):
        if _item_has_variation(item, target_var):
            return idx
    return None


def truncate_comment_one_line(clean_text: str, max_chars: int = 90) -> str:
    """
    Flattens a cleaned comment into a single compact line truncated cleanly
    at a word boundary <= max_chars.
    """
    if not clean_text:
        return ""
    single_line = re.sub(r"\s+", " ", clean_text).strip()
    if len(single_line) <= max_chars:
        return single_line

    limit = max(1, int(max_chars))
    cut = single_line[:limit]
    last_space = cut.rfind(" ")
    if last_space > int(limit * 0.45):
        cut = cut[:last_space]
    return cut.rstrip(" ,.;:!?–—-")


def would_auto_collapse_comment(
    *,
    clean_text: str,
    move_idx: int,
    last_visible_idx: int,
    var_entry_idx: Optional[int],
    is_explanatory: bool,
    already_seen_explanatory: bool,
    already_seen_in_session: bool,
    collapse_before_var: bool = False,
    collapse_ancestors: bool = False,
    collapse_session_dup: bool = False,
    min_length: int = 150,
) -> bool:
    """Returns True if automatic or explanatory rules want this comment collapsed."""
    if is_explanatory:
        return bool(already_seen_explanatory)

    if collapse_before_var and len(clean_text) >= int(min_length):
        if var_entry_idx is not None and move_idx < var_entry_idx:
            return True

    if collapse_ancestors and move_idx < last_visible_idx:
        return True

    if collapse_session_dup and already_seen_in_session:
        return True

    return False


def should_collapse_comment(
    *,
    manual_override: Optional[bool] = None,
    clean_text: str,
    move_idx: int,
    last_visible_idx: int,
    var_entry_idx: Optional[int],
    is_explanatory: bool,
    already_seen_explanatory: bool,
    already_seen_in_session: bool,
    collapse_before_var: bool = False,
    collapse_ancestors: bool = False,
    collapse_session_dup: bool = False,
    min_length: int = 150,
) -> bool:
    """
    Evaluates whether a comment should be rendered collapsed in the Trainer.

    Priority:
      1. manual_override (True => expanded / False => collapsed)
      2. is_explanatory (show full first time, collapse every time after)
      3. Enabled auto-collapse settings (all OFF by default)
    """
    if manual_override is True:
        return False
    if manual_override is False:
        return True

    return would_auto_collapse_comment(
        clean_text=clean_text,
        move_idx=move_idx,
        last_visible_idx=last_visible_idx,
        var_entry_idx=var_entry_idx,
        is_explanatory=is_explanatory,
        already_seen_explanatory=already_seen_explanatory,
        already_seen_in_session=already_seen_in_session,
        collapse_before_var=collapse_before_var,
        collapse_ancestors=collapse_ancestors,
        collapse_session_dup=collapse_session_dup,
        min_length=min_length,
    )
