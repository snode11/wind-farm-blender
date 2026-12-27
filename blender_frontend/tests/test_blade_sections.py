"""Regression checks for source-profile landmarks and a closed blade loft."""
import math
import unittest
from collections import Counter
from pathlib import Path

import numpy as np

from wfrl_blender import turbine_geometry
from wfrl_blender.turbine_geometry import _resample_ring, blade_mesh, geometry_data


class BladeSectionTests(unittest.TestCase):
    def test_source_landmarks_and_surface_order(self):
        for airfoil in geometry_data()['airfoils']:
            source=airfoil['coordinates']
            ring=_resample_ring(source,96)
            self.assertEqual(ring[48],tuple(min(source,key=lambda p:p[0])))
            self.assertEqual(ring[0][0],max(p[0] for p in source))
            self.assertEqual(len(set(ring)),96)
            for i in range(1,48):
                self.assertAlmostEqual(ring[i][0],ring[-i][0],places=12)
                self.assertGreater(ring[i][1],ring[-i][1])
            area=sum(a[0]*b[1]-a[1]*b[0] for a,b in zip(ring,ring[1:]+ring[:1]))/2
            self.assertGreater(area,0)

    def test_loft_is_closed_and_has_no_zero_length_edges(self):
        vertices,faces=blade_mesh()
        edges=Counter()
        for face in faces:
            for a,b in zip(face,face[1:]+face[:1]):
                self.assertGreater(math.dist(vertices[a],vertices[b]),1e-8)
                edges[tuple(sorted((a,b)))]+=1
        self.assertTrue(all(count==2 for count in edges.values()))
        self.assertAlmostEqual(max(v[2] for v in vertices),62.9999)
        self.assertEqual(min(v[2] for v in vertices),1.5)

    def test_rejects_odd_sampling_count(self):
        with self.assertRaises(ValueError):
            _resample_ring(geometry_data()['airfoils'][0]['coordinates'],95)


class SmoothPresentationTests(unittest.TestCase):
    def test_source_sections_preserved_before_tip_finish(self):
        data = geometry_data()
        vertices, _ = blade_mesh()
        for i, (span, curve, sweep, _, twist, chord, afid) in enumerate(data['blade_stations'][:-1]):
            profile = data['airfoils'][int(afid)-1]
            beta = math.radians(twist)
            for j, (x, y) in enumerate(_resample_ring(profile['coordinates'], 96)):
                u, v = (x-profile['reference'][0])*chord, (y-profile['reference'][1])*chord
                expected = (curve+u*math.sin(beta)+v*math.cos(beta),
                            sweep+u*math.cos(beta)-v*math.sin(beta), span+1.5)
                self.assertLess(math.dist(vertices[i*8*96+j], expected), 1e-10)

    def test_sections_match_native_fast_farm_surface(self):
        # The native zero-load surface is independent of blade_mesh(), so a
        # mirrored twist cannot pass here. Sections are compared after centring
        # each outline, in the axes of blade 1 at 2.5 deg upwind precone.
        assets = Path(turbine_geometry.__file__).parent / 'assets/mappo'
        with np.load(assets / 'reference-surfaces.npz', allow_pickle=False) as archive:
            native = archive['blades'][0].reshape(19, -1, 3).astype(float)
        cone = math.radians(2.5)
        axes = np.array([[math.cos(cone), 0, -math.sin(cone)], [0, 1, 0]])

        def outline(points):
            points = points - (points.max(axis=0) + points.min(axis=0)) / 2
            step = np.roll(points, -1, axis=0) - points
            return np.concatenate([points + step * t for t in np.arange(8) / 8])

        vertices = np.array(blade_mesh()[0])
        for station in range(18):
            shown = outline(vertices[station*8*96:(station*8+1)*96, :2])
            source = outline(native[station] @ axes.T)
            distance = np.linalg.norm(shown[:, None] - source[None], axis=2).min(axis=1)
            self.assertLess(math.sqrt((distance**2).mean()), 0.005, f'station {station}')

    def test_tip_contracts_to_one_vertex_without_flat_cap(self):
        vertices, faces = blade_mesh()
        tip = vertices[-1]
        self.assertEqual(sum(abs(p[2]-tip[2]) < 1e-9 for p in vertices), 1)
        widths = []
        for i in range(17*8, 17*8+24):
            ring = vertices[i*96:(i+1)*96]
            widths.append(max(p[1] for p in ring)-min(p[1] for p in ring))
        self.assertTrue(all(a > b > 0 for a, b in zip(widths, widths[1:])))
        self.assertTrue(all(len(face) == 3 for face in faces if len(vertices)-1 in face))

    def test_interpolation_has_shared_slopes_and_no_overshoot(self):
        from wfrl_blender.turbine_geometry import _smooth_slopes, _hermite
        xs, ys = [0., 1., 4., 5.], [0., 2., 2.5, 1.]
        slopes = _smooth_slopes(xs, ys)
        for i in range(3):
            h = xs[i+1]-xs[i]
            for k in range(101):
                value = _hermite(ys[i], ys[i+1], slopes[i], slopes[i+1], h, k/100)
                self.assertTrue(min(ys[i:i+2])-1e-12 <= value <= max(ys[i:i+2])+1e-12)
        for i in (1, 2):
            eps = 1e-6
            left_h, right_h = xs[i]-xs[i-1], xs[i+1]-xs[i]
            left = (ys[i]-_hermite(ys[i-1], ys[i], slopes[i-1], slopes[i], left_h, 1-eps/left_h))/eps
            right = (_hermite(ys[i], ys[i+1], slopes[i], slopes[i+1], right_h, eps/right_h)-ys[i])/eps
            self.assertAlmostEqual(left, right, places=4)


    def test_tip_has_rounded_pole_instead_of_a_cusp(self):
        vertices, _ = blade_mesh()
        tip = vertices[-1]
        ratios = []
        for offset in (1, 2, 3):
            ring = vertices[-1-offset*96:-1-(offset-1)*96]
            radius_squared = sum((p[0]-tip[0])**2+(p[1]-tip[1])**2 for p in ring)/96
            ratios.append(radius_squared/(tip[2]-ring[0][2]))
        # A rounded pole has r^2 proportional to axial distance; the previous
        # smoothstep taper collapsed into a cusp and fails this ratio check.
        self.assertLess(max(ratios)/min(ratios), 1.03)
