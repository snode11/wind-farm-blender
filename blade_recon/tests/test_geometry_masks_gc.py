"""Host checks for RGB occupancy, visible surface binding and original-pixel residuals."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camera import Camera, build_rig
from model import Rotor, TurbineConfig
from raster import rasterize, vertex_frames
from rgb_masks import BackgroundMaskConfig, background_instance_mask
from surface_observations import bind_observed_boundary
from surface_observations_subpixel import bind_points, refine
from texture_geometry import (FrameFeatures, LEGACY_VISIBILITY, VISIBILITY_PROTOCOL,
                              binding_visibility, ray_binding)


def unit(vector):
    return vector / np.linalg.norm(vector)


class OccupancyTests(unittest.TestCase):
    def test_default_closing_preserves_open_channel_and_fills_bounded_paint(self):
        reference = np.zeros((96, 96, 3), np.uint8)
        rgb = reference.copy()
        rgb[10:86, 10:86] = 200
        rgb[32:62, 32:62] = 0
        rgb[8:35, 47:49] = 0   # two-pixel channel to the image exterior
        rgb[66:74, 64:72] = 0  # independently bounded patch of paint
        control, _ = background_instance_mask(
            rgb, reference, replace(BackgroundMaskConfig(), close_kernel_px=1))
        self.assertEqual(control[[20, 45, 70], [47, 47, 68]].tolist(), [0, 0, 255])
        mask, detail = background_instance_mask(rgb, reference)
        self.assertEqual(mask[[20, 45, 70], [47, 47, 68]].tolist(), [0, 0, 255])
        self.assertFalse(mask[control == 0].any())
        self.assertEqual(detail['filled_bounded_hole_pixels'], 8 * 8)

    def test_default_closing_preserves_diagonal_exterior_connection(self):
        reference = np.zeros((32, 32, 3), np.uint8)
        rgb = reference.copy()
        rgb[4:28, 4:28] = 200
        rgb[10:20, 10:20] = 0
        for i in range(4, 11):
            rgb[i, i] = 0
        mask, detail = background_instance_mask(
            rgb, reference, BackgroundMaskConfig(rgb_sigma_px=.01))
        np.testing.assert_array_equal(mask > 0, rgb[..., 0] > 0)
        self.assertEqual(detail['filled_bounded_hole_pixels'], 0)


class BindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rotor = Rotor(TurbineConfig(n_sections=40, n_ring=32))
        cls.state = np.zeros(13)
        cls.vertices, _ = cls.rotor.forward(cls.state)
        cls.faces = cls.rotor.tpl.faces()
        cls.camera = build_rig(cls.rotor, back_m=150, W=320, H=250)[1]

    def test_oblique_tip_cap_agrees_across_raster_and_both_rays(self):
        face = 2503
        indices = self.faces[face]
        blade = self.vertices[0]
        triangle = blade.reshape(-1, 3)[indices]
        cap = unit(np.cross(triangle[1] - triangle[0], triangle[2] - triangle[0]))
        cap *= np.sign(cap @ (blade[-1].mean(0) - blade[-2].mean(0)))
        smooth_normals = np.stack([vertex_frames(v)[0] for v in self.vertices])
        smooth = smooth_normals[0].reshape(-1, 3)[indices].mean(0)
        outward = unit(cap - unit(smooth - (smooth @ cap) * cap))
        self.assertLess(smooth @ outward, 0.)
        center = triangle.mean(0) + 4. * outward
        forward = -outward
        right = unit(np.cross(forward, [0., 0., 1.]))
        rotation = np.stack([right, np.cross(forward, right), forward])
        transform = np.eye(4)
        transform[:3, :3], transform[:3, 3] = rotation, -rotation @ center
        camera = Camera('oblique-tip', 80, 60,
                        [[300., 0., 39.], [0., 300., 29.], [0., 0., 1.]], transform)
        uv = np.array([39., 29.])
        hit = ray_binding(camera, self.vertices, self.faces, uv)
        self.assertEqual((hit['blade_0based'], hit['face']), (0, face))
        visible = binding_visibility(camera, self.vertices, self.faces, hit)
        self.assertEqual(visible['reason'], 'VISIBLE_FIXED_FACE')
        self.assertAlmostEqual(visible['front_facing_cosine'], 1. / np.sqrt(2.))
        ras = rasterize(camera, self.vertices, self.faces, normals=smooth_normals)
        subpixel = bind_points(camera, self.rotor, self.state, [uv])
        self.assertEqual((int(ras.fid[29, 39]), subpixel.get('face'), subpixel['status']),
                         (face, [face], 'CANDIDATE_FIXED_TRIANGLE_BINDING'))
        self.assertEqual((subpixel['blade_0based'], subpixel['coverage']), (0, 1.))
        i = np.flatnonzero((ras.xs == 39) & (ras.ys == 29))[0]
        np.testing.assert_allclose(ras.bary[i], hit['barycentric'], atol=1e-7, rtol=0.)
        np.testing.assert_allclose(subpixel['barycentric'][0], hit['barycentric'], atol=1e-9, rtol=0.)

    def test_binding_preserves_one_boundary_pixel_for_each_binary_encoding(self):
        mask = np.zeros((self.camera.H, self.camera.W), bool)
        mask[146, 109] = True
        expected = bind_observed_boundary(self.camera, self.rotor, self.state, mask)
        self.assertEqual((expected['blade_0based'], expected['anchor_uv']), (1, [[109, 146]]))
        for value in (1, 255):
            with self.subTest(value=value):
                got = bind_observed_boundary(self.camera, self.rotor, self.state, mask.astype(np.uint8) * value)
                self.assertEqual((got.get('blade_0based'), got.get('bound_pixels'), len(got.get('anchor_uv', []))),
                                 (1, 1, 1))
                self.assertEqual(got, expected)

    def test_refinement_preserves_region_and_subpixel_boundary_for_each_binary_encoding(self):
        rgb = np.full((120, 160, 3), 180, np.uint8)
        mask = np.zeros(rgb.shape[:2], bool)
        mask[47:68, 64:95] = True
        rgb[mask] = 80
        detail = {'polarity': 'dark'}
        region, expected = refine(rgb, mask, detail)
        self.assertEqual(expected['v3_status'], 'REFINED_RGB_REGION')
        for value in (1, 255):
            with self.subTest(value=value):
                got, info = refine(rgb, mask.astype(np.uint8) * value, detail)
                np.testing.assert_array_equal(got, region)
                self.assertEqual(info, expected)
        empty, _ = refine(rgb, np.zeros(mask.shape, np.uint8), detail)
        self.assertEqual(empty.dtype, np.dtype(bool))

    def test_binding_and_refinement_reject_mismatched_or_nonbinary_masks(self):
        height, width = self.camera.H, self.camera.W
        rgb = np.zeros((height, width, 3), np.uint8)
        grayscale = np.zeros((height, width), np.uint8)
        grayscale[0, 0] = 127
        mixed = grayscale.copy()
        mixed[0, :2] = [1, 255]
        invalid = [np.zeros((height + 1, width), bool), np.zeros((height, width, 1), bool),
                   grayscale, mixed]
        for mask in invalid:
            with self.subTest(shape=mask.shape, level=mask.max(), entry='binding'):
                with self.assertRaises(ValueError):
                    bind_observed_boundary(self.camera, self.rotor, self.state, mask)
            with self.subTest(shape=mask.shape, level=mask.max(), entry='refinement'):
                with self.assertRaises(ValueError):
                    refine(rgb, mask, {'polarity': 'dark'})


class ReprojectionTests(unittest.TestCase):
    def test_depth_failure_penalty_uses_original_pixels_at_each_fit_scale(self):
        full = Camera('full', 320, 248,
                      [[100., 0., 159.5], [0., 100., 123.5], [0., 0., 1.]], np.eye(4))
        triangle = np.array([[-1., -1., 5.], [-1., 1., 5.], [1., -1., 5.]])
        vertices = np.stack([triangle, triangle + [10., 0., 0.], triangle - [10., 0., 0.]])
        faces = np.array([[0, 1, 2]])
        binding = {'blade_0based': 0, 'face': 0, 'barycentric': [.2, .3, .5]}
        point = np.asarray(binding['barycentric']) @ triangle
        offset = np.array([1.25, -2.75])
        entry = {'camera_index': 0, 'binding': binding, 'uv': full.project(point[None])[0][0] - offset,
                 'quality': {'localization_sigma_px': 1.}}
        hidden = vertices - [0., 0., 10.]
        for scale in (1., .5, .35):
            fit = full.scaled(scale)
            if scale == .35:
                self.assertNotEqual(fit.W / full.W, fit.H / full.H)
            for protocol in (LEGACY_VISIBILITY, VISIBILITY_PROTOCOL):
                with self.subTest(scale=scale, protocol=protocol):
                    feature = FrameFeatures([entry], [], [full], [fit], faces, 1., visibility=protocol)
                    np.testing.assert_allclose(feature.residuals(vertices), offset, atol=1e-11, rtol=0.)
                    np.testing.assert_allclose(feature.residuals(hidden), [30., 30.], atol=1e-11, rtol=0.)


if __name__ == '__main__':
    unittest.main()
