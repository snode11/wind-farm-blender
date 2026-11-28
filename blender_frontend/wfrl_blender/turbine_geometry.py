"""Selectable blade display meshes from packaged geometry and Python stdlib.

The loft uses reference-point aligned airfoil sections,
structural twist, and interpolation of the 19 AeroDyn stations. Local blade
coordinates are x axial/downstream, y chordwise, z radial. No backend imports.
"""
from __future__ import annotations

from bisect import bisect_right
from functools import lru_cache
import json
import math
from pathlib import Path


# Packaged section geometry shares the NREL station coordinates. Selecting a
# display model does not change the saved NREL motion or run a new solver.
MODELS = {
    'nrel5mw': ('assets/nrel5mw_geometry.json', 'NREL 5MW 预弯改型'),
    'rootkink': ('assets/rootkink_geometry.json', '自改结构（叶根拐点改型）'),
}
DEFAULT_MODEL = 'nrel5mw'
# Display-only spanwise shear toward local -x; radial binding stays unchanged.
ROOT_CANT_DEG = {'rootkink': 5.0}

# Manual rigid scenes use one fixed sampling level for all simultaneous views.
# Recorded flexible blades retain their independent source sampling.
MANUAL_DISPLAY_SAMPLING = {'OVERVIEW': (4, 48), 'BALANCED': (6, 64), 'CLOSEUP': (8, 96)}


def model_label(model=DEFAULT_MODEL):
    return MODELS.get(model, MODELS[DEFAULT_MODEL])[1]


@lru_cache(maxsize=len(MODELS))
def geometry_data(model=DEFAULT_MODEL):
    asset = MODELS.get(model, MODELS[DEFAULT_MODEL])[0]
    return json.loads((Path(__file__).parent / asset).read_text(encoding='utf-8'))


TOWER_TOP_HEIGHT_M = geometry_data()['scalars']['TowerHt']


def hub_position():
    """Hub relative to tower ground origin, before nacelle yaw, in metres."""
    scalars = geometry_data()["scalars"]
    tilt = math.radians(-scalars["ShftTilt"])
    return (scalars["OverHang"] * math.cos(tilt), 0.0,
            TOWER_TOP_HEIGHT_M + scalars["Twr2Shft"] - scalars["OverHang"] * math.sin(tilt))


def _resample_ring(points, count):
    """Anchor LE/TE and sample each surface at matching cosine-spaced chords.

    The packaged contours run upper TE -> LE -> lower TE. The single seam
    vertex is the TE midpoint; finite trailing-edge thickness is retained at
    the adjacent samples without duplicate vertices on sharp-edge profiles.
    """
    if count < 12 or count % 2:
        raise ValueError("Airfoil sampling requires an even count >= 12")
    points = [tuple(p) for p in points]
    leading = min(range(len(points)), key=lambda i: points[i][0])
    upper, lower = list(reversed(points[:leading + 1])), points[leading:]
    def at_x(surface, x):
        xs = [p[0] for p in surface]
        j = max(0, min(bisect_right(xs, x) - 1, len(xs) - 2))
        a, b = surface[j], surface[j + 1]
        t = (x - a[0]) / (b[0] - a[0])
        return (x, a[1] + t * (b[1] - a[1]))
    xmin, xmax = points[leading][0], max(p[0] for p in points)
    half = count // 2
    ring = []
    for i in range(count):
        x = xmin + (xmax - xmin) * .5 * (1 + math.cos(math.tau * i / count))
        ring.append(at_x(upper if i <= half else lower, x))
    ring[0] = (xmax, .5 * (points[0][1] + points[-1][1]))
    ring[half] = points[leading]
    return ring


def _ring_faces(rings, count):
    faces = []
    for ring in range(rings - 1):
        a, b = ring * count, (ring + 1) * count
        for j in range(count):
            k = (j + 1) % count
            faces.append((a + j, a + k, b + k, b + j))
    faces.extend((tuple(reversed(range(count))), tuple(range((rings - 1) * count, rings * count))))
    return faces


def _smooth_slopes(xs, ys):
    """Shape-preserving Hermite slopes on nonuniform source stations."""
    widths = [b - a for a, b in zip(xs, xs[1:])]
    slopes = [(b - a) / h for a, b, h in zip(ys, ys[1:], widths)]
    result = [slopes[0]]
    for i in range(1, len(ys) - 1):
        left, right = slopes[i - 1], slopes[i]
        if left * right <= 0:
            result.append(0.0)
        else:
            w1, w2 = 2 * widths[i] + widths[i - 1], widths[i] + 2 * widths[i - 1]
            result.append((w1 + w2) / (w1 / left + w2 / right))
    return result + [slopes[-1]]


def _hermite(a, b, da, db, width, t):
    return ((2*t**3 - 3*t**2 + 1)*a + (t**3 - 2*t**2 + t)*width*da
            + (-2*t**3 + 3*t**2)*b + (t**3 - t**2)*width*db)


@lru_cache(maxsize=4 * len(MODELS))
def blade_mesh(subdiv=8, ring_points=96, model=DEFAULT_MODEL):
    """Smooth source-station loft with a presentation-only tapered tip.

    Source sections are lofted through the penultimate station. Rootkink also
    applies a display-only upwind shear. The last 1.3666 m closes smoothly to
    one vertex at the original radial extent;
    this tip finish is illustrative, not a replacement aerodynamic dataset.
    """
    if subdiv < 1 or ring_points < 12:
        raise ValueError("Blade loft needs positive subdivision and at least 12 outline points")
    data = geometry_data(model)
    sections = []
    for span, curve, sweep, _, twist, chord, afid in data["blade_stations"]:
        airfoil = data["airfoils"][int(afid) - 1]
        ref = airfoil["reference"]
        beta = math.radians(twist)
        ring = []
        for x, y in _resample_ring(airfoil["coordinates"], ring_points):
            u, v = (x - ref[0]) * chord, (y - ref[1]) * chord
            tangent = u * math.cos(beta) + v * math.sin(beta)
            axial = -u * math.sin(beta) + v * math.cos(beta)
            ring.append((curve + axial, sweep + tangent, data["scalars"]["HubRad"] + span))
        sections.append(ring)
    spans = [ring[0][2] for ring in sections]
    slopes = [[_smooth_slopes(spans, [ring[j][axis] for ring in sections])
               for axis in range(2)] for j in range(ring_points)]
    vertices = []
    tip_center = tuple(sum(p[axis] for p in sections[-1]) / ring_points for axis in range(2))
    for i in range(len(sections) - 1):
        width = spans[i + 1] - spans[i]
        is_tip = i == len(sections) - 2
        steps = max(24, subdiv) if is_tip else subdiv
        for k in range(steps):
            # Cluster rings at the rounded pole. sqrt(1-t^3) has zero first
            # and second derivatives at the shoulder, and a rounded pole
            # (radius squared proportional to distance from the tip).
            t = math.sin(math.pi * k / (2 * steps)) if is_tip else k / steps
            taper = math.sqrt(max(0.0, 1 - t**3)) if is_tip else 1.0
            for j, (p, q) in enumerate(zip(sections[i], sections[i + 1])):
                xy = [_hermite(p[axis], q[axis], slopes[j][axis][i],
                               slopes[j][axis][i + 1], width, t) for axis in range(2)]
                vertices.append((*[tip_center[axis] + (xy[axis] - tip_center[axis])*taper
                                   for axis in range(2)], spans[i] + width*t))
    rings = len(vertices) // ring_points
    # Close the terminal ring with a triangle fan at the tip.
    faces = _ring_faces(rings, ring_points)[:-1]
    tip = len(vertices)
    vertices.append((*tip_center, spans[-1]))
    last = (rings - 1)*ring_points
    faces.extend((last + j, last + (j + 1) % ring_points, tip) for j in range(ring_points))
    lean = math.tan(math.radians(ROOT_CANT_DEG.get(model, 0.0)))
    if lean:
        root = data["scalars"]["HubRad"]
        vertices = [(x - (z - root)*lean, y, z) for x, y, z in vertices]
    # Swapping airfoil (chord, thickness) into (axial, tangent) reverses winding.
    return vertices, [tuple(reversed(face)) for face in faces]


def tower_mesh(ring_points=64):
    if ring_points < 3:
        raise ValueError('Tower rings require at least three vertices')
    stations = geometry_data()["tower_stations"]
    vertices = [(diameter * 0.5 * math.cos(2 * math.pi * i / ring_points),
                 diameter * 0.5 * math.sin(2 * math.pi * i / ring_points), elevation)
                for elevation, diameter in stations for i in range(ring_points)]
    return vertices, _ring_faces(len(stations), ring_points)


def tower_side_polygon_ids(mesh, ring_points=64):
    """Match the canonical ring construction before mapping side polygons to triangles."""
    if ring_points < 3:
        raise ValueError('Tower rings require at least three vertices')
    stations = geometry_data()['tower_stations']
    expected = _ring_faces(len(stations), ring_points)
    actual = [tuple(p.vertices) for p in mesh.polygons]
    if actual != expected:
        raise ValueError('Tower has no verified construction-region mapping')
    return frozenset(ring * ring_points + j
                     for ring in range(len(stations)-1) for j in range(ring_points))
