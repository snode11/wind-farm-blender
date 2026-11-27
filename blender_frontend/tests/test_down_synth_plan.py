"""T1 Down synthetic view: outlines, sequence parsing and pass scheduling."""
import unittest

import numpy as np

from wfrl_blender.down_synth import plan, shapes, textures


class OutlineTests(unittest.TestCase):
    def test_reference_levels_load_and_share_the_grid(self):
        grid, keys = shapes.outlines()
        self.assertEqual(set(keys), set(shapes.LEVELS))
        self.assertEqual(grid[0], 0.0)
        self.assertTrue(np.all(np.diff(grid) > 0))
        for left, right in keys.values():
            self.assertTrue(np.all(right >= left))

    def test_intermediate_level_lies_between_neighbours(self):
        _, left2, right2 = shapes.outline(2.0)
        _, left3, right3 = shapes.outline(3.0)
        _, left, right = shapes.outline(2.5)
        np.testing.assert_allclose(left, (left2 + left3) / 2)
        np.testing.assert_allclose(right, (right2 + right3) / 2)

    def test_flat_tips_have_no_bands(self):
        self.assertEqual(shapes.band_mix(0.0), 0.0)
        self.assertEqual(shapes.band_mix(0.5), 0.0)
        self.assertEqual(shapes.band_mix(1.0), 1.0)

    def test_band_coordinate_follows_measured_band_ends(self):
        ends = shapes.tip_bands()[4.0]
        np.testing.assert_allclose(shapes.band_coordinate(4.0, [0.0, *ends]), [0, 1, 2, 3])
        middle = shapes.band_coordinate(2.5, [(shapes.tip_bands()[2.0][0] + shapes.tip_bands()[3.0][0]) / 2])
        np.testing.assert_allclose(middle, [1.0])
        self.assertTrue(np.all(np.diff(shapes.band_coordinate(1.5, np.linspace(0, .3, 50))) > 0))


class SequenceTests(unittest.TestCase):
    def test_tokens(self):
        specs = plan.parse_sequence('0, 0 > 3，2@0.4/-0.05r10; 4')
        self.assertEqual([(s.level_start, s.level_end) for s in specs], [(0, 0), (0, 3), (2, 2), (4, 4)])
        self.assertEqual((specs[2].track_y, specs[2].slope, specs[2].rpm), (.4, -.05, 10))

    def test_invalid_tokens_are_rejected(self):
        for text in ('', 'x', '5', '1@1.5', '1/0.2', '1r100'):
            with self.assertRaises(ValueError, msg=text):
                plan.parse_sequence(text)


class ScheduleTests(unittest.TestCase):
    def test_sequence_passes_move_right_to_left_on_near_straight_tracks(self):
        cfg = plan.PlanConfig(shape_mode='SEQUENCE', sequence='0, 0>3, 2', passes=5, track_mode='RANDOM',
                              slope_max=.1, seed=3)
        result = plan.build_plan(cfg)
        self.assertEqual(len(result['passes']), 5)
        self.assertEqual([p['level_start'] for p in result['passes']], [0, 0, 2, 0, 0])
        self.assertEqual(result['passes'][1]['level_end'], 3)
        previous = -1.0
        for entry in result['passes']:
            self.assertLessEqual(abs(entry['slope']), plan.MAX_SLOPE)
            self.assertGreater(entry['u_enter'], cfg.aspect)
            self.assertLess(entry['u_exit'], 0)
            self.assertGreater(entry['t_enter'], previous)
            previous = entry['t_exit']
            for u in (0.0, cfg.aspect):
                self.assertGreaterEqual(plan.track_v(entry, u, cfg.aspect), plan.TRACK_MIN_V - 1e-9)
                self.assertLessEqual(plan.track_v(entry, u, cfg.aspect), plan.TRACK_MAX_V + 1e-9)
        self.assertGreaterEqual(result['frames'] / result['fps'], result['passes'][-1]['t_exit'])

    def test_in_pass_transition_and_hidden_gaps(self):
        result = plan.build_plan(plan.PlanConfig(shape_mode='SEQUENCE', sequence='0>3', passes=2))
        entry = result['passes'][0]
        early = plan.state_at(result, entry['t_enter'] + 1e-6)
        late = plan.state_at(result, entry['t_exit'] - 1e-6)
        self.assertAlmostEqual(early['level'], 0.0)
        self.assertAlmostEqual(late['level'], 3.0)
        self.assertGreater(early['tip_u'], late['tip_u'])
        gap = (entry['t_exit'] + result['passes'][1]['t_enter']) / 2
        self.assertFalse(plan.state_at(result, gap)['visible'])

    def test_rpm_sets_speed_and_interval(self):
        slow = plan.build_plan(plan.PlanConfig(rpm=6, passes=2))
        fast = plan.build_plan(plan.PlanConfig(rpm=12, passes=2))
        self.assertAlmostEqual(fast['passes'][0]['speed'], 2 * slow['passes'][0]['speed'], places=5)
        self.assertAlmostEqual(fast['passes'][1]['t_center'] - fast['passes'][0]['t_center'], 60 / 36, places=5)

    def test_duration_mode_and_determinism(self):
        cfg = plan.PlanConfig(length_mode='DURATION', duration_s=8, shape_mode='RANDOM', rpm_mode='RANDOM',
                              track_mode='RANDOM', seed=7)
        first, second = plan.build_plan(cfg), plan.build_plan(cfg)
        self.assertEqual(first, second)
        self.assertEqual(first['frames'], 200)
        for entry in first['passes']:
            self.assertLess(entry['t_enter'], 8)
            self.assertTrue(cfg.rpm_min <= entry['rpm'] <= cfg.rpm_max)


class TextureTests(unittest.TestCase):
    def test_textures_are_deterministic_rgb(self):
        first = textures.ground(96, 54, seed=4)
        self.assertEqual(first.shape, (54, 96, 3))
        self.assertEqual(first.dtype, np.uint8)
        np.testing.assert_array_equal(first, textures.ground(96, 54, seed=4))
        self.assertEqual(textures.tower(64, 16, seed=1).shape, (16, 64, 3))


if __name__ == '__main__':
    unittest.main()
