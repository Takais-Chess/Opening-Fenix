import pytest

from opening_fenix.gui.widgets.board_widget import (
    ChessBoardWidget,
    compute_creator_move_arrow_visuals,
)


def test_prio_scaling_uses_percentage_ratio_not_rank_order():
    """Position A (90/6/4) should show a much steeper drop than Position B (40/35/25)."""
    # Position A: 90%, 6%, 4% -> ratios 1.0, 6/90, 4/90
    a1_op, a1_thk = compute_creator_move_arrow_visuals(90 / 90, base_opacity=87, base_thickness=50, prio_mode="both", opacity_strength=70, thickness_strength=55)
    a2_op, a2_thk = compute_creator_move_arrow_visuals(6 / 90, base_opacity=87, base_thickness=50, prio_mode="both", opacity_strength=70, thickness_strength=55)
    a3_op, a3_thk = compute_creator_move_arrow_visuals(4 / 90, base_opacity=87, base_thickness=50, prio_mode="both", opacity_strength=70, thickness_strength=55)

    # Position B: 40%, 35%, 25% -> ratios 1.0, 35/40, 25/40
    b1_op, b1_thk = compute_creator_move_arrow_visuals(40 / 40, base_opacity=87, base_thickness=50, prio_mode="both", opacity_strength=70, thickness_strength=55)
    b2_op, b2_thk = compute_creator_move_arrow_visuals(35 / 40, base_opacity=87, base_thickness=50, prio_mode="both", opacity_strength=70, thickness_strength=55)
    b3_op, b3_thk = compute_creator_move_arrow_visuals(25 / 40, base_opacity=87, base_thickness=50, prio_mode="both", opacity_strength=70, thickness_strength=55)

    assert a1_op == b1_op == 87
    assert a1_thk == pytest.approx(b1_thk)
    # Second and third moves in B (35%, 25%) must be much darker & thicker than in A (6%, 4%)
    assert b2_op > a2_op + 25
    assert b3_op > a3_op + 20
    assert b2_thk > a2_thk + 0.15
    assert b3_thk > a3_thk + 0.15


def test_prio_modes_and_strength_controls():
    u_op, u_thk = compute_creator_move_arrow_visuals(0.1, base_opacity=87, base_thickness=50, prio_mode="uniform")
    assert u_op == 87
    assert u_thk == pytest.approx(1.0)

    # Higher opacity_strength fades low-prio moves more
    mild_op, mild_thk = compute_creator_move_arrow_visuals(0.1, base_opacity=87, base_thickness=50, prio_mode="opacity", opacity_strength=20)
    strong_op, strong_thk = compute_creator_move_arrow_visuals(0.1, base_opacity=87, base_thickness=50, prio_mode="opacity", opacity_strength=100)
    assert strong_op < mild_op < 87
    assert mild_thk == pytest.approx(1.0) and strong_thk == pytest.approx(1.0)

    # Higher thickness_strength thins low-prio moves more
    t_mild_op, t_mild_thk = compute_creator_move_arrow_visuals(0.1, base_opacity=87, base_thickness=50, prio_mode="thickness", thickness_strength=20)
    t_strong_op, t_strong_thk = compute_creator_move_arrow_visuals(0.1, base_opacity=87, base_thickness=50, prio_mode="thickness", thickness_strength=100)
    assert t_mild_op == 87 and t_strong_op == 87
    assert t_strong_thk < t_mild_thk < 1.0


def test_independent_outline_widths_on_board_widget(qtbot):
    bw = ChessBoardWidget()
    qtbot.addWidget(bw)

    # Defaults match user's chosen standard
    assert bw.creator_move_arrow_opacity == 87
    assert bw.creator_move_arrow_outline is True
    assert bw.creator_move_arrow_outline_width == 40
    assert bw.solution_arrow_outline_width == 100

    # Changing one does not affect the other
    bw.set_solution_arrow_style(outline=True, outline_width=180)
    bw.set_creator_move_arrow_style(outline=True, outline_width=35, prio_mode="both", prio_opacity_strength=85, prio_thickness_strength=65)
    assert bw.solution_arrow_outline_width == 180
    assert bw.creator_move_arrow_outline_width == 35
    assert bw.creator_move_arrow_prio_mode == "both"
    assert bw.creator_move_arrow_prio_opacity_strength == 85
    assert bw.creator_move_arrow_prio_thickness_strength == 65
