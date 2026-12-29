from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, UniqueConstraint, Float, Boolean, Index
from sqlalchemy.orm import declarative_base, relationship
import datetime

# --- REPERTOIRE DATABASE SCHEMA ---
Base = declarative_base()

class Metadata(Base):
    """Stores global settings for this specific repertoire database."""
    __tablename__ = 'metadata'
    key = Column(String, primary_key=True)
    value = Column(String, nullable=True)

class Position(Base):
    __tablename__ = 'positions'
    id = Column(Integer, primary_key=True)
    fen = Column(String, unique=True, nullable=False)
    
    # Content
    comment = Column(String, nullable=True) 
    variation_1 = Column(String, nullable=True, index=True) 
    variation_2 = Column(String, nullable=True, index=True) 
    variation_3 = Column(String, nullable=True, index=True)
    
    # Cached Inheritance (Denormalization for Speed)
    cached_v1 = Column(String, nullable=True, index=True)
    cached_v2 = Column(String, nullable=True, index=True)
    cached_v3 = Column(String, nullable=True, index=True)
    
    # Analysis
    analysis_depth = Column(Integer, nullable=True, index=True)
    good_moves = Column(String, nullable=True) 
    
    # Metrics
    popularity = Column(Integer, default=0) 
    popularity_elo = Column(String, nullable=True) 
    engine_eval = Column(Integer, nullable=True)
    
    # Overhaul & Hole tracking
    last_overhaul_review = Column(DateTime, nullable=True)
    is_hole_exempt = Column(Boolean, default=False, index=True)
    hole_exempt_modes = Column(String, default="")
    is_explanatory_comment = Column(Boolean, default=False)

class Move(Base):
    __tablename__ = 'moves'
    id = Column(Integer, primary_key=True)
    from_position_id = Column(Integer, ForeignKey('positions.id'), nullable=False)
    to_position_id = Column(Integer, ForeignKey('positions.id'), nullable=False, index=True)
    uci = Column(String(10), nullable=False) 
    san = Column(String(10), nullable=False)
    
    priority_score = Column(Float, default=0.0, index=True)
    nag = Column(Integer, default=0) 

    from_position = relationship("Position", foreign_keys=[from_position_id], backref="outgoing_moves")
    to_position = relationship("Position", foreign_keys=[to_position_id], backref="incoming_moves")
    
    __table_args__ = (
        UniqueConstraint('from_position_id', 'uci', name='_from_pos_uci_uc'),
        Index('ix_moves_to_pos_prio', 'to_position_id', 'priority_score'),
    )

class RepertoireMove(Base):
    """
    Marks a move as being part of the user's active repertoire.
    """
    __tablename__ = 'repertoire_moves'
    id = Column(Integer, primary_key=True)
    move_id = Column(Integer, ForeignKey('moves.id'), nullable=False)
    level = Column(Integer, default=1, index=True) 
    is_active = Column(Boolean, default=True, index=True)
    
    move = relationship("Move")
    __table_args__ = (
        UniqueConstraint('move_id', name='_rep_move_uc'),
        Index('ix_rep_moves_active_level_move', 'is_active', 'level', 'move_id'),
    )

class RepertoireLevel(Base):
    """Defines the available levels (e.g. 'Basic', 'Advanced')."""
    __tablename__ = 'repertoire_levels'
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    order = Column(Integer, nullable=False, unique=True)
    target_elo = Column(Integer, default=1500)

class LichessData(Base):
    __tablename__ = 'lichess_data'
    id = Column(Integer, primary_key=True)
    fen = Column(String, nullable=False)
    elo_range = Column(String, nullable=False, index=True)
    moves_json = Column(String, nullable=False) 
    fetched_at = Column(DateTime, nullable=True, default=datetime.datetime.now)

    __table_args__ = (UniqueConstraint('fen', 'elo_range', name='_fen_elo_uc'),)

class MovePriority(Base):
    """Stores per-Elo priority scores for moves so multi-Elo courses support instant switching."""
    __tablename__ = 'move_priorities'
    id = Column(Integer, primary_key=True)
    move_id = Column(Integer, ForeignKey('moves.id', ondelete='CASCADE'), nullable=False)
    elo_range = Column(String, nullable=False, index=True)
    priority_score = Column(Float, default=0.0)

    __table_args__ = (
        UniqueConstraint('move_id', 'elo_range', name='_move_elo_prio_uc'),
        Index('ix_move_priorities_elo_move', 'elo_range', 'move_id'),
    )


# --- USER PROFILE DATABASE SCHEMA ---
UserBase = declarative_base()

class TrainingData(UserBase):
    """
    Stores learning progress for a specific user.
    Linked to repertoire by name and move by FEN+UCI (stable identifiers).
    """
    __tablename__ = 'training_data'
    id = Column(Integer, primary_key=True)
    repertoire_name = Column(String, nullable=False)
    fen = Column(String, index=True, nullable=False) # The position BEFORE the move
    move_uci = Column(String, nullable=False)
    
    box = Column(Integer, default=0, index=True) 
    next_due = Column(DateTime, default=datetime.datetime.now, index=True)
    streak = Column(Integer, default=0)
    last_review = Column(DateTime, nullable=True)
    
    __table_args__ = (
        UniqueConstraint('repertoire_name', 'fen', 'move_uci', name='_user_rep_move_uc'),
        Index('ix_training_data_repo_due', 'repertoire_name', 'next_due'),
        Index('ix_training_data_repo_uci', 'repertoire_name', 'move_uci'),
    )

class UserRepertoireSettings(UserBase):
    """
    Stores user-specific settings for a repertoire (e.g. active level).
    """
    __tablename__ = 'user_repertoire_settings'
    repertoire_name = Column(String, primary_key=True)
    active_level = Column(Integer, default=1)
    comment_language = Column(String, default="auto")
    active_lichess_elo = Column(String, nullable=True, default=None)
    rating = Column(Float, default=800.0)
    last_rating_update = Column(DateTime, nullable=True)
    
    # Caching columns for faster UI updates
    last_new_count = Column(Integer, default=0)
    last_due_count = Column(Integer, default=0)
    last_dist_json = Column(String, nullable=True) # JSON representation of the box distribution
    stats_updated_at = Column(DateTime, nullable=True)


class GameSyncCursor(UserBase):
    """Stores incremental sync watermarks per online platform and username."""
    __tablename__ = 'game_sync_cursors'
    id = Column(Integer, primary_key=True)
    platform = Column(String, nullable=False)  # "lichess" | "chesscom"
    username = Column(String, nullable=False)  # stored lowercased
    last_synced_at = Column(DateTime, nullable=True)
    last_game_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint('platform', 'username', name='_sync_cursor_plat_user_uc'),
    )


class ImportedGame(UserBase):
    """Stores lightweight metadata for imported online games matched against repertoires."""
    __tablename__ = 'imported_games'
    id = Column(Integer, primary_key=True)
    platform = Column(String, nullable=False, index=True)
    username = Column(String, nullable=False)
    external_game_id = Column(String, nullable=False)
    played_at = Column(DateTime, nullable=False, index=True)
    user_color = Column(String(1), nullable=False)  # "w" | "b"
    opponent_name = Column(String, nullable=True)
    opponent_rating = Column(Integer, nullable=True)
    time_control = Column(String, nullable=True)
    result = Column(String(8), nullable=True)  # "win" | "loss" | "draw"
    game_url = Column(String, nullable=True)
    matched_repertoire = Column(String, nullable=True, index=True)
    deviation_type = Column(String, nullable=False, default="unmatched", index=True)  # "user" | "opponent" | "none" | "unmatched"
    deviation_ply = Column(Integer, nullable=True)
    deviation_fen = Column(String, nullable=True)
    played_uci = Column(String(10), nullable=True)
    played_san = Column(String(16), nullable=True)
    expected_uci = Column(String(10), nullable=True)
    expected_san = Column(String(16), nullable=True)
    opening_uci_moves = Column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint('platform', 'external_game_id', name='_imp_game_plat_ext_uc'),
        Index('ix_imported_games_repo_dev_played', 'matched_repertoire', 'deviation_type', 'played_at'),
    )


class UserDeviationItem(UserBase):
    """Deduplicated user opening deviations aggregated across imported games."""
    __tablename__ = 'user_deviation_items'
    id = Column(Integer, primary_key=True)
    repertoire_name = Column(String, nullable=False, index=True)
    fen = Column(String, nullable=False)  # 4-field normalized FEN before expected move
    expected_uci = Column(String(10), nullable=False)
    expected_san = Column(String(16), nullable=False)
    last_played_uci = Column(String(10), nullable=True)
    last_played_san = Column(String(16), nullable=True)
    deviation_ply = Column(Integer, nullable=True)
    occurrences = Column(Integer, default=1)
    status = Column(String, default="pending", index=True)  # "pending" | "resolved" | "dismissed"
    last_seen_at = Column(DateTime, nullable=False, index=True)
    last_game_id = Column(Integer, ForeignKey('imported_games.id', ondelete='SET NULL'), nullable=True)

    __table_args__ = (
        UniqueConstraint('repertoire_name', 'fen', 'expected_uci', name='_user_dev_repo_fen_uci_uc'),
        Index('ix_user_dev_repo_status_seen', 'repertoire_name', 'status', 'last_seen_at'),
    )


class UserSeenComment(UserBase):
    """Tracks explanatory comments a user has already viewed at least once."""
    __tablename__ = 'user_seen_comments'
    id = Column(Integer, primary_key=True)
    repertoire_name = Column(String, nullable=False)
    fen = Column(String, nullable=False, index=True)  # 4-field normalized FEN
    seen_at = Column(DateTime, default=datetime.datetime.now)

    __table_args__ = (
        UniqueConstraint('repertoire_name', 'fen', name='_user_seen_comment_uc'),
    )
