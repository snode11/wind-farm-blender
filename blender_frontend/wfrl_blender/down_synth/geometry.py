"""Image-space geometry of the T1 Down blade strip."""
from math import ceil, floor

import numpy as np

from . import shapes


def blade_outline(state, aspect):
    """Return (left u, right u, v) in frame heights, empty between passes.

    state_at places tip_u relative to the left edge of the frame of this aspect
    and includes climb in tip_v. The outline extends beyond the frame edges.
    """
    if not state['visible']:
        return np.empty(0), np.empty(0), np.empty(0)
    grid, left, right = shapes.outline(state['level'])
    sway = state.get('tip_sway') or 0.0
    if sway:
        bend = sway * shapes.sway_profile(grid)
        left, right = left + bend, right + bend
    return state['tip_u'] + left, state['tip_u'] + right, state['tip_v'] + grid


def visible_bbox_px(left, right, rows, width, height):
    """Bounds of the strip inside [0, width] x [0, height], in output pixels."""
    if not len(rows):
        return None
    top, bottom = max(0.0, rows[0]), min(float(height), rows[-1])
    if top >= bottom:
        return None

    # Interpolate both strip edges where the top and bottom of the image cut a face.
    y = np.r_[top, rows[(rows > top) & (rows < bottom)], bottom]
    left, right = np.interp(y, rows, left), np.interp(y, rows, right)
    x0, x1 = max(0.0, left.min()), min(float(width), right.max())
    if x0 >= x1:
        return None

    # Between rows a face enters or leaves at right=0 or left=width.
    visible_y = [y[(right >= 0) & (left <= width)]]
    for edge, boundary in ((right, 0.0), (left, width)):
        distance = edge - boundary
        i = np.flatnonzero(distance[:-1] * distance[1:] < 0)
        fraction = distance[i] / (distance[i] - distance[i + 1])
        visible_y.append(y[i] + fraction * (y[i + 1] - y[i]))
    clipped = np.concatenate(visible_y)
    # Round outwards so the box encloses even a subpixel sliver of the blade.
    return [floor(x0 * 100) / 100, floor(clipped.min() * 100) / 100,
            ceil(x1 * 100) / 100, ceil(clipped.max() * 100) / 100]
