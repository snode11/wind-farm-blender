"""Red/white paint observations in original RGB pixel-centre coordinates."""
from collections import Counter
from dataclasses import dataclass

import cv2
import numpy as np

try:
    from .rgb_masks import binary_mask
except ImportError:
    from rgb_masks import binary_mask


UNKNOWN = -1
NOMINAL_M = (0.25, 1.0, 1.7, 2.45, 3.15, 3.9)


@dataclass
class PaintBands:
    point: np.ndarray     # (N, 2), x, y
    normal: np.ndarray    # (N, 2), unit vectors from white into red
    boundary: np.ndarray  # 1..6 from the tip, or UNKNOWN


def _ordered_labels(labels, white, valid_ids, unknown):
    """Only a jointly visible triple can anchor component identities."""
    votes = Counter()
    for x in np.flatnonzero(labels.any(axis=0)):
        y = np.flatnonzero(labels[:, x])
        runs = np.split(y, np.flatnonzero(np.diff(y) > 1) + 1)
        if len(runs) != 3 or unknown[y[0]:y[-1]+1, x].any():
            continue
        ids = tuple(labels[run[0], x] for run in runs)
        if len(set(ids)) != 3 or not set(ids) <= valid_ids:
            continue
        if all(white[a[-1]+1:b[0], x].any() for a, b in zip(runs, runs[1:])):
            votes[ids] += 1
    if len(votes) != 1 or max(votes.values()) < 3:
        return {}
    return {label: 2*i+1 for i, label in enumerate(next(iter(votes)))}


def _crossing(y, step, labels, chroma, white, support):
    """Interpolate the local half contrast without crossing a mask hole."""
    inside = y - step * np.arange(3)
    inside = inside[(inside >= 0) & (inside < len(labels))]
    inside = inside[labels[inside] == labels[y]]
    if len(inside) < 2:
        return None
    peak = np.argmax(chroma[inside])
    profile = list(inside[:peak+1][::-1])
    for k in range(1, 4):
        j = y + step*k
        if not 0 <= j < len(labels) or not support[j] or labels[j]:
            return None
        profile.append(j)
        if white[j]:
            break
    else:
        return None
    values = chroma[profile]
    mid = (values[0] + values[-1]) / 2
    change = np.flatnonzero(np.diff(values >= mid))
    if len(change) != 1 or values[0] - values[-1] < 35:
        return None
    k = change[0]
    return profile[k] + step * (values[k] - mid) / (values[k] - values[k+1])


def extract_paint_bands(rgb, mask, unknown=None, *, inward='+y'):
    """Scan from tip towards root (+y in T1Down, or -y, +x, -x).

    The scan axis is a view convention. Clipped or isolated stripes without
    an unambiguous three-stripe anchor retain their points with ID -1.
    True pixels in unknown are excluded from colour and ordering evidence.
    """
    rgb = np.asarray(rgb)
    if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8:
        raise ValueError('expected uint8 RGB')
    if inward not in ('+y', '-y', '+x', '-x'):
        raise ValueError('invalid inward axis')
    mask = binary_mask(mask, rgb.shape[:2])
    unknown = np.zeros_like(mask) if unknown is None else binary_mask(unknown, mask.shape)
    if inward[1] == 'x':
        rgb, mask, unknown = rgb.swapaxes(0, 1), mask.T, unknown.T
    if inward[0] == '-':
        rgb, mask, unknown = rgb[::-1], mask[::-1], unknown[::-1]

    empty = PaintBands(np.empty((0, 2)), np.empty((0, 2)), np.empty(0, int))
    y, x = np.nonzero(mask & ~unknown)
    if not len(y):
        return empty
    r, g, b = rgb[y, x].astype(np.float32).T
    # Orange has an excess of green over blue even on a shaded cable.
    red = (r >= 55) & (r - np.maximum(g, b) >= 35) & (np.abs(g-b) <= 10)
    if not red.any():
        return empty
    x0, x1 = x[red].min(), x[red].max()+1
    y0, y1 = max(0, y[red].min()-3), y[red].max()+4
    roi = np.s_[y0:y1, x0:x1]
    core = np.zeros(mask[roi].shape, np.uint8)
    core[y[red]-y0, x[red]-x0] = 1
    _, labels, stats, _ = cv2.connectedComponentsWithStats(core)
    valid_ids = {i for i, (left, top, w, h, area) in enumerate(stats)
                 if i and w >= 5 and area >= 10}
    r, g, b = rgb[roi].astype(np.float32).transpose(2, 0, 1)
    support = mask[roi] & ~unknown[roi] & (np.abs(g-b) <= 10)
    white = support & (np.minimum(g, b) >= 55) & (np.abs(r-g) <= 12) & (np.abs(r-b) <= 12)
    chroma = r - (g+b)*0.5
    order = _ordered_labels(labels, white, valid_ids, unknown[roi])
    rows = []
    for label in sorted(valid_ids):
        left, _, width, _, _ = stats[label]
        for side, step in enumerate((-1, 1)):
            points = []
            for col in range(left, left+width):
                ys = np.flatnonzero(labels[:, col] == label)
                if not len(ys) or len(ys) != ys[-1]-ys[0]+1:
                    continue
                pos = _crossing(ys[0 if side == 0 else -1], step, labels[:, col],
                                chroma[:, col], white[:, col], support[:, col])
                if pos is not None:
                    points.append((col, pos))
            # A local line fit gives a tangent even for a curved stripe.
            group = np.asarray(points)
            for u, v in points:
                near = group[(abs(group[:, 0]-u) <= 4) & (abs(group[:, 1]-v) <= 3)]
                if len(near) < 3:
                    continue
                dx, dy = (near - near.mean(axis=0)).T
                slope = dx @ dy / (dx @ dx)
                nx, ny = step * np.array([slope, -1]) / np.hypot(slope, 1)
                rows.append((u+x0, v+y0, nx, ny, order[label]+side if label in order else UNKNOWN))
    if not rows:
        return empty
    a = np.array(rows)
    if inward[0] == '-':
        a[:, 1] = len(mask)-1-a[:, 1]
        a[:, 3] *= -1
    if inward[1] == 'x':
        a = a[:, [1, 0, 3, 2, 4]]
    return PaintBands(a[:, :2], a[:, 2:4], a[:, 4].astype(int))
