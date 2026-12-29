"""Parametric calibration & tolerance test card for Bambu Lab H3C (0.4 mm nozzle).

Features:
- Metric screw clearance through-holes (M2, M3, M4, M5) on upper row (Y = +6.5 mm)
- Heat-set insert pilot through-holes (M2, M3, M4, M5) on lower row (Y = -6.5 mm)
- Right-edge PCB / plate slot gauges (1.6 mm, 2.0 mm, 3.0 mm)
- Top-left orientation datum chamfer (-X, +Y) and subtle top/bottom edge chamfers
"""

from build123d import (
    Axis,
    BuildPart,
    BuildSketch,
    Circle,
    Locations,
    Mode,
    Rectangle,
    chamfer,
    extrude,
    fillet,
)

# Card body dimensions (mm)
CARD_LEN = 72.0
CARD_WID = 32.0
CARD_THK = 5.0
CORNER_FILLET = 3.0
INDEX_CHAMFER = 6.0
EDGE_CHAMFER = 0.35

# Hole rows (mm)
HOLE_X_POSITIONS = (-22.0, -10.0, 2.0, 14.0)
CLEARANCE_ROW_Y = 6.5
INSERT_ROW_Y = -6.5

# Metric clearance through-hole diameters (M2, M3, M4, M5)
CLEARANCE_HOLE_DIAS = (2.2, 3.2, 4.3, 5.3)

# Heat-set insert pilot through-hole diameters (M2, M3, M4, M5)
INSERT_PILOT_DIAS = (3.2, 4.0, 5.6, 6.4)

# Right-edge PCB / plate slot gauges (mm)
SLOT_DEPTH = 6.0
SLOT_Y_POSITIONS = (8.5, 0.0, -8.5)
SLOT_WIDTHS = (1.6, 2.0, 3.0)
SLOT_CUT_OVERSHOOT = 2.0

# Single BuildPart construction for clean parametric B-Rep output
with BuildPart() as bp:
    with BuildSketch() as profile:
        Rectangle(CARD_LEN, CARD_WID)
        top_left_verts = [v for v in profile.vertices() if v.X < 0 and v.Y > 0]
        other_verts = [v for v in profile.vertices() if not (v.X < 0 and v.Y > 0)]
        fillet(other_verts, radius=CORNER_FILLET)
        chamfer(top_left_verts, length=INDEX_CHAMFER)

    extrude(amount=CARD_THK)

    # 2. Cut metric clearance holes (Row 1) and heat-set insert pilot holes (Row 2)
    with BuildSketch(bp.faces().sort_by(Axis.Z)[-1]):
        for x_pos, dia in zip(HOLE_X_POSITIONS, CLEARANCE_HOLE_DIAS):
            with Locations((x_pos, CLEARANCE_ROW_Y)):
                Circle(radius=dia / 2.0)

        for x_pos, dia in zip(HOLE_X_POSITIONS, INSERT_PILOT_DIAS):
            with Locations((x_pos, INSERT_ROW_Y)):
                Circle(radius=dia / 2.0)

        # 3. Cut right-edge PCB / plate slot gauges into +X edge
        slot_center_x = CARD_LEN / 2.0 - SLOT_DEPTH / 2.0 + SLOT_CUT_OVERSHOOT / 2.0
        slot_len = SLOT_DEPTH + SLOT_CUT_OVERSHOOT
        for y_pos, width in zip(SLOT_Y_POSITIONS, SLOT_WIDTHS):
            with Locations((slot_center_x, y_pos)):
                Rectangle(slot_len, width)

    extrude(amount=-CARD_THK, mode=Mode.SUBTRACT)

    # 4. Subtle top/bottom edge chamfers for lead-in and elephant-foot relief
    top_edges = bp.faces().sort_by(Axis.Z)[-1].edges()
    bottom_edges = bp.faces().sort_by(Axis.Z)[0].edges()
    chamfer(list(top_edges) + list(bottom_edges), length=EDGE_CHAMFER)

part = bp.part
result = part
