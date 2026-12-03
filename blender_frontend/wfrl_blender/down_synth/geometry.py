"""Image-space geometry of the T1 Down blade strip."""
from dataclasses import dataclass
from math import ceil, floor

import numpy as np

from . import plan as planning
from . import shapes


READOUT_CONVENTION = dict(direction='top_to_bottom', frame_time_reference='first_output_row_center',
                          row_time_s='time_s + rolling_shutter_ms / 1000 * row / max(output_height - 1, 1)',
                          row_index='zero_based_after_crop', outside_frame='nearest_output_row_time',
                          segment_boundary='sample only passes of the output frame segment',
                          pose_reference='readout time of the uppermost sampled blade section',
                          tip_px='left endpoint of the uppermost sampled blade section, before frame clipping')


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


@dataclass
class BladeExposure:
    state: dict
    left: np.ndarray
    right: np.ndarray
    rows: np.ndarray
    below_tip: np.ndarray
    face_starts: np.ndarray | None = None

    def bbox_px(self, scale, offset, width, height):
        left, right, rows = self.left * scale, self.right * scale, self.rows * scale + offset
        if self.face_starts is None:
            return visible_bbox_px(left, right, rows, width, height)
        # Each scanline is a separate strip. Clip its faces without bridging a jump between lines.
        i = self.face_starts
        i = i[(rows[i + 1] > rows[i]) & (rows[i + 1] > 0) & (rows[i] < height)]
        dy = rows[i + 1] - rows[i]
        first = np.maximum(0., -rows[i] / dy)
        last = np.minimum(1., (height - rows[i]) / dy)
        for edge in (right, width - left):
            delta = edge[i + 1] - edge[i]
            crossing = np.divide(-edge[i], delta, out=np.zeros_like(delta), where=delta != 0)
            first = np.where(delta > 0, np.maximum(first, crossing), first)
            last = np.where(delta < 0, np.minimum(last, crossing), last)
            last[(delta == 0) & (edge[i] <= 0)] = -1
        keep = first < last
        if not keep.any():
            return None
        i, first, last = i[keep], first[keep], last[keep]

        def endpoints(values):
            delta = values[i + 1] - values[i]
            return np.array([values[i] + first * delta, values[i] + last * delta])

        y = endpoints(rows)
        return [floor(max(0., endpoints(left).min()) * 100) / 100,
                floor(max(0., y.min()) * 100) / 100,
                ceil(min(float(width), endpoints(right).max()) * 100) / 100,
                ceil(min(float(height), y.max()) * 100) / 100]


def _readout_strip(plan, entry, times, active, width, height, aspect, index):
    """Intersect each physical scanline with the piecewise-linear outline at its own time."""
    scale = width / aspect
    offset = (height - scale) / 2
    grid, left_edge, right_edge = shapes.outline(entry['level'])
    pose = np.zeros((len(times), 4))
    pose[active] = [planning.pass_pose(plan, entry, t) for t in times[active]]
    u, v, sway = pose[:, :3].T
    # The strips outside the crop use its first/last row time, including for an off-screen tip or shadow.
    edges = (np.arange(height + 1) - offset) / scale
    low = np.clip(np.r_[-np.inf, edges] - v, 0, grid[-1])
    high = np.clip(np.r_[edges, np.inf] - v, 0, grid[-1])
    occupied = active & (high > low)
    if not occupied.any():
        return None

    # Keep every measured outline knot inside the row. Repeated endpoints pad the strip so its
    # topology is constant across motion-blur samples, including at a step in the climb.
    slots = min(len(grid), ceil(1 / (scale * np.diff(grid).min())) + 1)
    indices = grid.searchsorted(low[1:-1], side='right')[:, None] + np.arange(slots)
    interior = np.minimum(grid[np.minimum(indices, len(grid) - 1)], high[1:-1, None])
    bands = np.column_stack((low[1:-1], interior, high[1:-1]))
    depth = np.concatenate((np.clip(grid, low[0], high[0]), bands.ravel(), np.clip(grid, low[-1], high[-1])))
    counts = np.full(len(times), bands.shape[1])
    counts[[0, -1]] = len(grid)
    line = np.repeat(np.arange(len(times)), counts)
    bend = sway[line] * np.interp(depth, grid, shapes.sway_profile(grid))
    left = u[line] + np.interp(depth, grid, left_edge) + bend
    right = u[line] + np.interp(depth, grid, right_edge) + bend
    rows = v[line] + depth
    tip_line = np.flatnonzero(occupied)[0]
    tip = counts[:tip_line].sum()
    unused = ~occupied[line]
    left[unused] = right[unused] = left[tip]
    rows[unused], depth[unused] = rows[tip], depth[tip]
    faces = np.flatnonzero(line[:-1] == line[1:])
    return BladeExposure(planning.state_at(plan, times[tip_line], index), left, right, rows, depth, faces)


def exposure_outline(plan, state, aspect, width, height, rolling_shutter_ms, segment=None, index=None):
    """Sample the blade for one exposure. The first output row centre is at state['time_s']."""
    if not rolling_shutter_ms:
        if not state['visible']:
            return None
        left, right, rows = blade_outline(state, aspect)
        return BladeExposure(state, left, right, rows, rows - state['tip_v'])
    start = state['time_s']
    times = start + np.arange(height) / max(height - 1, 1) * (rolling_shutter_ms / 1000)
    times = np.r_[times[0], times, times[-1]]
    # A pass gap spans at least the maximum readout. Recorded exposures stay inside their segment.
    for entry, lo, hi in planning.readout_passes(plan, times[0], times[-1], segment):
        active = (times >= lo) & (times <= hi)
        if active.any():
            strip = _readout_strip(plan, entry, times, active, width, height, aspect, index)
            if strip is not None:
                return strip
    return None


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
