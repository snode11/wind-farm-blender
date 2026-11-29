"""Blade outlines of the T1 Down synthetic view, interpolated by deflection level.

Each reference level is measured at the native resolution of its T1 Down field
frame and stored in that frame's heights relative to the tip point (the top of
the blade): row ``s`` lies ``s`` below the tip, ``left``/``right`` are the
horizontal offsets of the outer blade edges. The measured boundary is smoothed
along its length (an airfoil blade has no jagged edges), so an outline placed at
``reference_tip`` follows the blade of its frame within a few pixels; rows below
the frame continue the edge tangent. Levels 0 and 0.5 have a
flat tip edge; levels 1 to 4 end in a pointed tip that bends further inward with
the level. Intermediate levels interpolate linearly row by row between the two
neighbouring reference levels.
"""
import json
from functools import lru_cache
from pathlib import Path

import numpy as np

ASSET = Path(__file__).resolve().parent.parent / 'assets' / 'down_synth' / 'blade_outlines.json'
LEVELS = (0.0, 0.5, 1.0, 2.0, 3.0, 4.0)
MAX_LEVEL = LEVELS[-1]
# Length below the tip over which the in-view tip sway fades out, frame heights.
TIP_SWAY_LENGTH = .08
# Band coordinate thresholds of the tip marking (red, white, red); see ``band_coordinate``.
TIP_BANDS = (1.0, 2.0, 3.0)


@lru_cache(maxsize=1)
def outlines():
    data = json.loads(ASSET.read_text(encoding='utf-8'))
    grid = np.asarray(data['grid'], float)
    keys = {}
    for level in LEVELS:
        entry = data['outlines'][format(level, 'g')]
        keys[level] = (np.asarray(entry['left'], float), np.asarray(entry['right'], float))
    if any(len(left) != len(grid) or len(right) != len(grid) for left, right in keys.values()):
        raise ValueError('blade outline rows do not match the grid')
    return grid, keys


@lru_cache(maxsize=1)
def tip_bands():
    """Measured ends of the red, white and red tip bands per pointed level, frame heights below the tip."""
    data = json.loads(ASSET.read_text(encoding='utf-8'))
    return {level: tuple(data['outlines'][format(level, 'g')]['tip_bands']) for level in LEVELS if level >= 1.0}


def clamp_level(level):
    return min(max(float(level), 0.0), MAX_LEVEL)


def outline(level):
    """``(s, left, right)`` arrays of the outline at a continuous deflection level."""
    grid, keys = outlines()
    level = clamp_level(level)
    upper = next(index for index, value in enumerate(LEVELS) if value >= level)
    if LEVELS[upper] == level:
        left, right = keys[level]
        return grid, left.copy(), right.copy()
    low, high = LEVELS[upper - 1], LEVELS[upper]
    weight = (level - low) / (high - low)
    (left0, right0), (left1, right1) = keys[low], keys[high]
    return grid, left0 + (left1 - left0) * weight, right0 + (right1 - right0) * weight


def band_coordinate(level, s):
    """Map distances ``s`` below the tip to the band coordinate: 0-1 red, 1-2 white, 2-3 red.

    Band ends interpolate between the measured pointed levels; flat levels use level 1.
    """
    bands = tip_bands()
    level = max(clamp_level(level), 1.0)
    upper = next(value for value in LEVELS if value >= level)
    lower = max(value for value in LEVELS if value <= level)
    weight = 0.0 if upper == lower else (level - lower) / (upper - lower)
    ends = [a + (b - a) * weight for a, b in zip(bands[lower], bands[upper])]
    s = np.asarray(s, float)
    return np.where(s <= ends[2], np.interp(s, [0.0, *ends], [0.0, 1.0, 2.0, 3.0]), 3.0 + (s - ends[2]) / ends[2])


def band_mix(level):
    """Visibility of the tip bands: none on the flat tips, full from level 1."""
    return min(max((clamp_level(level) - .5) / .5, 0.0), 1.0)


def sway_profile(grid):
    """Weight of the tip sway along the blade: 1 at the tip, smoothly 0 from ``TIP_SWAY_LENGTH`` down."""
    x = np.clip(1.0 - np.asarray(grid, float) / TIP_SWAY_LENGTH, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def extents(level, tip_v=None):
    """Largest left and right reach from the tip, clipped at the frame bottom when positioned."""
    grid, left, right = outline(level)
    bottom = grid[-1] if tip_v is None else max(1.0 - tip_v, 0.0)
    stop = grid.searchsorted(bottom, side='right')
    min_left, max_right = left[:stop].min(), right[:stop].max()
    if stop < len(grid):
        min_left = min(min_left, np.interp(bottom, grid, left))
        max_right = max(max_right, np.interp(bottom, grid, right))
    return float(max(0.0, -min_left)), float(max(0.0, max_right))
