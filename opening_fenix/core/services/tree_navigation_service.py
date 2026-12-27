import chess
from collections import deque
from sqlalchemy.orm import Session
from sqlalchemy import text, func
from typing import List, Dict, Set, Optional, Any
from opening_fenix.core.db.models import Position, Move
from opening_fenix.core.logger import logger

class TreeNavigationService:
    def __init__(self, session: Session):
        self.repo_session = session
        self._move_parent_cache = None 
        self._variation_structure_cache: Dict[str, Dict[str, List[str]]] = {}
        self._variation_tree_data_cache: Dict[str, Dict[str, Any]] = {}
        self._variation_filter_cache: Dict[str, Any] = {}
        self._variation_entry_fen_cache: Dict[str, Optional[str]] = {}
        if session is not None:
            try:
                from sqlalchemy import event as _sa_event
                @_sa_event.listens_for(session, "after_commit")
                def _clear_nav_caches(_sess):
                    self._variation_structure_cache.clear()
                    self._variation_tree_data_cache.clear()
                    self._variation_filter_cache.clear()
                    self._variation_entry_fen_cache.clear()
            except Exception:
                pass

    def get_history_for_move_recursive(self, move_id: int, variation_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Uses a recursive CTE to find the sequence of moves that led to this one.
        Efficiently finds ancestors without loading the entire DB.
        If variation_name is provided, it prioritizes moves belonging to that variation.
        """
        if not self.repo_session: return []

        params: Dict[str, Any] = {"move_id": move_id}
        if variation_name:
            params["v"] = variation_name
            params["v_json"] = f'%"{variation_name}"%'
            best_parent_subquery = """
                SELECT m2.id FROM moves m2
                JOIN positions p2 ON m2.from_position_id = p2.id
                WHERE m2.to_position_id = a.from_id
                ORDER BY
                    CASE WHEN (
                        p2.variation_1 = :v OR p2.variation_2 = :v OR p2.variation_3 = :v
                        OR p2.cached_v1 = :v OR p2.cached_v2 = :v OR p2.cached_v3 = :v
                        OR p2.variation_1 LIKE :v_json OR p2.variation_2 LIKE :v_json OR p2.variation_3 LIKE :v_json
                        OR p2.cached_v1 LIKE :v_json OR p2.cached_v2 LIKE :v_json OR p2.cached_v3 LIKE :v_json
                    ) THEN 1 ELSE 0 END DESC,
                    m2.priority_score DESC
                LIMIT 1
            """
        else:
            best_parent_subquery = """
                SELECT m2.id FROM moves m2
                WHERE m2.to_position_id = a.from_id
                ORDER BY m2.priority_score DESC
                LIMIT 1
            """

        try:
            pos_cols = {
                r[1]
                for r in self.repo_session.execute(text("PRAGMA table_info(positions)")).fetchall()
            }
        except Exception:
            pos_cols = set()
        expl_sql = (
            "COALESCE(p.is_explanatory_comment, 0) AS is_explanatory_comment"
            if "is_explanatory_comment" in pos_cols
            else "0 AS is_explanatory_comment"
        )

        # Recursive CTE to find all ancestor moves
        # We start from move_id and work backwards
        query = text(f"""
            WITH RECURSIVE ancestors(id, from_id, to_id, uci, san, level, nag) AS (
                SELECT id, from_position_id, to_position_id, uci, san, 0, nag
                FROM moves
                WHERE id = :move_id
                UNION ALL
                SELECT m.id, m.from_position_id, m.to_position_id, m.uci, m.san, a.level + 1, m.nag
                FROM moves m
                JOIN ancestors a ON m.to_position_id = a.from_id
                WHERE m.id = ({best_parent_subquery})
                LIMIT 50 -- Safety limit for depth
            )
            SELECT a.*, p.fen, p.comment, {expl_sql},
                   p.variation_1, p.variation_2, p.variation_3,
                   p.cached_v1, p.cached_v2, p.cached_v3
            FROM ancestors a
            JOIN positions p ON a.to_id = p.id
            ORDER BY a.level DESC
        """)
        
        try:
            results = self.repo_session.execute(query, params).fetchall()
            history = []
            for r in results:
                history.append({
                    'san': r.san, 
                    'uci': r.uci, 
                    'fen': r.fen, 
                    'comment': r.comment,
                    'nag': r.nag,
                    'is_explanatory_comment': bool(r.is_explanatory_comment),
                    'variation_1': r.variation_1,
                    'variation_2': r.variation_2,
                    'variation_3': r.variation_3,
                    'cached_v1': r.cached_v1,
                    'cached_v2': r.cached_v2,
                    'cached_v3': r.cached_v3,
                })
            return history
        except Exception as e:
            logger.error(f"Error fetching history with recursive CTE: {e}")
            return []

    def get_absolute_ancestor_fen(self, move_id: int) -> Optional[str]:
        """Finds the root-most FEN for a given move."""
        query = text("""
            WITH RECURSIVE ancestors(from_id, level) AS (
                SELECT from_position_id, 0
                FROM moves
                WHERE id = :move_id
                UNION ALL
                SELECT m.from_position_id, a.level + 1
                FROM moves m
                JOIN ancestors a ON m.to_position_id = a.from_id
                WHERE m.id = (SELECT id FROM moves WHERE to_position_id = a.from_id ORDER BY priority_score DESC LIMIT 1)
                LIMIT 50
            )
            SELECT p.fen
            FROM ancestors a
            JOIN positions p ON a.from_id = p.id
            ORDER BY a.level DESC
            LIMIT 1
        """)
        try:
            result = self.repo_session.execute(query, {"move_id": move_id}).fetchone()
            if result:
                # EPD to FEN for full color/castling info if possible
                board = chess.Board()
                board.set_epd(result.fen)
                return board.fen()
            return None
        except Exception as e:
            logger.error(f"Error finding absolute ancestor: {e}")
            return None

    def get_variation_roots(self, variation_name: str) -> Set[int]:
        if not self.repo_session: return set()
        v_like = f'%"{variation_name}"%'
        roots = self.repo_session.query(Position.id).filter(
            (Position.variation_1 == variation_name) | (Position.variation_1.like(v_like)) |
            (Position.variation_2 == variation_name) | (Position.variation_2.like(v_like)) |
            (Position.variation_3 == variation_name) | (Position.variation_3.like(v_like))
        ).all()
        return {r.id for r in roots}

    def get_variation_tree_data(self, lang: Optional[str] = None) -> Dict[str, Any]:
        """Returns cached 3-level variation tree data for the Miller-columns popover."""
        from opening_fenix.core.services.variation_tree_builder import build_variation_tree_data
        lang_key = (lang or "").lower()
        if self.repo_session and lang_key in self._variation_tree_data_cache:
            return self._variation_tree_data_cache[lang_key]
        data = build_variation_tree_data(self.repo_session, lang=lang)
        if self.repo_session:
            self._variation_tree_data_cache[lang_key] = data
        return data

    def get_variation_structure(self, lang: Optional[str] = None) -> Dict[str, List[str]]:
        """
        Scans all positions to build a hierarchy of variations (V1 -> [V2, V2, ...]).
        Handles inheritance: If a position has V2 but no V1, it inherits V1 from its ancestors.
        Optionally localizes variation names to target language (e.g. 'de', 'en', 'all').
        """
        if not self.repo_session: return {}
        lang_key = (lang or "").lower()
        if lang_key in self._variation_structure_cache:
            return self._variation_structure_cache[lang_key]
        
        # 1. Fetch all positions that have ANY variation tag
        # Join with moves to get the max incoming priority for each position
        results = self.repo_session.query(
            Position.id, Position.variation_1, Position.variation_2, Position.variation_3,
            Position.cached_v1, Position.cached_v2,
            func.max(Move.priority_score).label('max_prio')
        ).outerjoin(
            Move, Move.to_position_id == Position.id
        ).filter(
            (Position.variation_1 != None) | 
            (Position.variation_2 != None) | 
            (Position.variation_3 != None) |
            (Position.cached_v1 != None) |
            (Position.cached_v2 != None) |
            (Position.cached_v3 != None)
        ).group_by(Position.id).all()

        structure = {} # V1 -> set(V2)
        v1_prios = {}  # V1 -> max_prio
        v2_prios = {}  # (V1, V2) -> max_prio
        from opening_fenix.core.utils import parse_variation_name

        for pos_id, v1, v2, v3, cv1, cv2, prio in results:
            prio = prio if prio is not None else 0.0

            # Use cached inheritance if variation tags are missing on the position itself
            if not v1: v1 = cv1
            if not v2: v2 = cv2

            # Final fallbacks for robustness
            if not v1 or (v1 and not v2 and v3): 
                if not v1:
                    v1 = self._find_ancestor_variation(pos_id, 1)
                if not v2:
                    v2 = self._find_ancestor_variation(pos_id, 2)
                
            if not v1: v1 = "Sonstiges"
            if lang and v1 != "Sonstiges":
                v1 = parse_variation_name(v1, lang=lang)
            if lang and v2 and v2 != "Sonstiges":
                v2 = parse_variation_name(v2, lang=lang)
            
            v1_prios[v1] = max(v1_prios.get(v1, 0.0), prio)
            if v1 not in structure:
                structure[v1] = set()
            
            if v2:
                structure[v1].add(v2)
                key = (v1, v2)
                v2_prios[key] = max(v2_prios.get(key, 0.0), prio)

        # Sort V1s by priority descending, but keep "Sonstiges" at the bottom
        # Use a very low priority for "Sonstiges" to push it down
        def v1_sort_key(name):
            if name == "Sonstiges": return -1.0
            return v1_prios.get(name, 0.0)

        sorted_v1s = sorted(structure.keys(), key=v1_sort_key, reverse=True)
        
        # Build final result with sorted V2s
        res = {}
        for v1 in sorted_v1s:
            v2s = list(structure[v1])
            # Sort V2s by their priority within this V1, also putting "Sonstiges" children at the bottom if any
            sorted_v2s = sorted(v2s, key=lambda v2: (-1.0 if v2 == "Sonstiges" else v2_prios.get((v1, v2), 0.0)), reverse=True)
            res[v1] = sorted_v2s

        self._variation_structure_cache[lang_key] = res
        return res

    def _find_ancestor_variation(self, pos_id: int, level: int) -> Optional[str]:
        """Helper to find the nearest ancestor variation name if not present on current position."""
        col = "variation_1" if level == 1 else "variation_2"
        query = text(f"""
            WITH RECURSIVE ancestors(from_id) AS (
                SELECT from_position_id FROM moves WHERE to_position_id = :pos_id
                UNION ALL
                SELECT m.from_position_id FROM moves m JOIN ancestors a ON m.to_position_id = a.from_id
                LIMIT 100
            )
            SELECT p.{col} FROM ancestors a JOIN positions p ON a.from_id = p.id WHERE p.{col} IS NOT NULL LIMIT 1
        """)
        row = self.repo_session.execute(query, {"pos_id": pos_id}).fetchone()
        return row[0] if row else None

    def get_variation_filter_info(self, variation_name: str) -> Dict[str, Set[int]]:
        """
        Returns info needed for variation filtering:
        - roots: IDs of positions explicitly tagged with this variation.
        - lead_up: IDs of positions on the path from starting position to these roots.
        """
        if not self.repo_session: return {"roots": set(), "lead_up": set()}
        
        if variation_name in self._variation_filter_cache:
            return self._variation_filter_cache[variation_name]
        
        # 1. Find all positions explicitly tagged
        v_like = f'%"{variation_name}"%'
        roots = self.repo_session.query(Position.id).filter(
            (Position.variation_1 == variation_name) | (Position.variation_1.like(v_like)) |
            (Position.variation_2 == variation_name) | (Position.variation_2.like(v_like)) |
            (Position.variation_3 == variation_name) | (Position.variation_3.like(v_like))
        ).all()
        root_ids = {r.id for r in roots}
        
        if not root_ids:
            empty_res = {"roots": set(), "lead_up": set()}
            self._variation_filter_cache[variation_name] = empty_res
            return empty_res

        # 2. Find all lead-up positions via a single in-memory reverse BFS over Move edges
        all_edges = self.repo_session.query(Move.from_position_id, Move.to_position_id).all()
        parents_map: Dict[int, List[int]] = {}
        for from_id, to_id in all_edges:
            if to_id:
                parents_map.setdefault(to_id, []).append(from_id)

        lead_up_ids = set()
        queue = deque(root_ids)
        visited = set(root_ids)
        while queue:
            curr_id = queue.popleft()
            for p_id in parents_map.get(curr_id, ()):
                lead_up_ids.add(p_id)
                if p_id not in visited:
                    visited.add(p_id)
                    queue.append(p_id)

        # Remove the roots themselves from lead_up if they were included
        lead_up_ids -= root_ids
        
        res = {
            "roots": root_ids,
            "lead_up": lead_up_ids
        }
        self._variation_filter_cache[variation_name] = res
        return res

    def get_variation_entry_point_fen(self, variation_name: str, training_manager=None) -> Optional[str]:
        """
        Finds the FEN of the earliest position (shortest path from root) tagged with this variation.
        """
        if not self.repo_session or not variation_name:
            return None

        if variation_name in self._variation_entry_fen_cache:
            return self._variation_entry_fen_cache[variation_name]

        # In-memory fast path when TrainingManager's graph caches are already warm
        pos_cache = getattr(training_manager, "_pos_cache", None) if training_manager is not None else None
        forward_cache = getattr(training_manager, "_forward_moves_cache", None) if training_manager is not None else None
        if pos_cache is not None and forward_cache is not None:
            from opening_fenix.core.chess_text import matches_variation_name

            mem_roots = [
                p for p in pos_cache.values()
                if matches_variation_name(p.variation_1, variation_name)
                or matches_variation_name(p.variation_2, variation_name)
                or matches_variation_name(p.variation_3, variation_name)
            ]
            if not mem_roots:
                self._variation_entry_fen_cache[variation_name] = None
                return None
            if len(mem_roots) == 1:
                self._variation_entry_fen_cache[variation_name] = mem_roots[0].fen
                return mem_roots[0].fen

            root_fen_by_id = {p.id: p.fen for p in mem_roots}
            children_map: Dict[int, List[int]] = {}
            from_ids: Set[int] = set()
            to_ids: Set[int] = set()
            for from_id, moves_list in forward_cache.items():
                if not moves_list:
                    continue
                from_ids.add(from_id)
                c_list = children_map.setdefault(from_id, [])
                for m in moves_list:
                    c_list.append(m.to_position_id)
                    if m.to_position_id:
                        to_ids.add(m.to_position_id)
            start_ids = sorted(from_ids - to_ids)
            if not start_ids:
                start_ids = sorted(set(pos_cache.keys()) - to_ids)
            if not start_ids and pos_cache:
                start_ids = [min(pos_cache.keys())]
            queue = deque([(sid, 0) for sid in start_ids])
            visited = set(start_ids)
            while queue:
                curr_id, depth = queue.popleft()
                if curr_id in root_fen_by_id:
                    res_fen = root_fen_by_id[curr_id]
                    self._variation_entry_fen_cache[variation_name] = res_fen
                    return res_fen
                if depth > 100:
                    continue
                for child_id in children_map.get(curr_id, ()):
                    if child_id not in visited:
                        visited.add(child_id)
                        queue.append((child_id, depth + 1))
            res_fen = mem_roots[0].fen
            self._variation_entry_fen_cache[variation_name] = res_fen
            return res_fen
        
        # 1. Find all positions explicitly tagged
        v_like = f'%"{variation_name}"%'
        roots = self.repo_session.query(Position.id, Position.fen).filter(
            (Position.variation_1 == variation_name) | (Position.variation_1.like(v_like)) |
            (Position.variation_2 == variation_name) | (Position.variation_2.like(v_like)) |
            (Position.variation_3 == variation_name) | (Position.variation_3.like(v_like))
        ).all()
        
        if not roots:
            self._variation_entry_fen_cache[variation_name] = None
            return None
            
        if len(roots) == 1:
            self._variation_entry_fen_cache[variation_name] = roots[0].fen
            return roots[0].fen

        # 2. If multiple, find the one with shortest path from the absolute starting position
        root_fen_by_id = {r.id: r.fen for r in roots}
        all_edges = self.repo_session.query(Move.from_position_id, Move.to_position_id).all()
        children_map: Dict[int, List[int]] = {}
        from_ids: Set[int] = set()
        to_ids: Set[int] = set()
        for from_id, to_id in all_edges:
            children_map.setdefault(from_id, []).append(to_id)
            from_ids.add(from_id)
            if to_id:
                to_ids.add(to_id)

        # Compute starting positions (roots of DAG) in Python to avoid huge NOT IN (...) bind lists
        start_ids = sorted(from_ids - to_ids)
        if not start_ids:
            all_pos_ids = {pid for (pid,) in self.repo_session.query(Position.id).all()}
            start_ids = sorted(all_pos_ids - to_ids)
        if not start_ids:
            first_pos = self.repo_session.query(Position.id).order_by(Position.id).first()
            if first_pos:
                start_ids = [first_pos.id]
            else:
                return None

        queue = deque([(sid, 0) for sid in start_ids])
        visited = set(start_ids)
        
        while queue:
            curr_id, depth = queue.popleft()
            
            # Check if this is one of our target roots
            if curr_id in root_fen_by_id:
                res_fen = root_fen_by_id[curr_id]
                self._variation_entry_fen_cache[variation_name] = res_fen
                return res_fen
            
            if depth > 100: continue # Safety limit
            
            # Find children moves from pre-fetched adjacency map
            for child_id in children_map.get(curr_id, ()):
                if child_id not in visited:
                    visited.add(child_id)
                    queue.append((child_id, depth + 1))
                    
        # Fallback: just return the first one found if BFS failed
        res_fen = roots[0].fen
        self._variation_entry_fen_cache[variation_name] = res_fen
        return res_fen
