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


class SmoothnessTests(unittest.TestCase):
    def test_reference_edges_have_no_steps(self):
        """Edges are smooth curves: no row-to-row jumps or slope reversals typical of pixel stairs."""
        grid, keys = shapes.outlines()
        for level, (left, right) in keys.items():
            for edge in (left, right):
                inside = grid > .01
                slope = np.diff(edge[inside]) / np.diff(grid[inside])
                curvature = np.abs(np.diff(slope)) * np.diff(grid[inside])[1:]
                self.assertLess(curvature.max(), .02, level)


class SequenceTests(unittest.TestCase):
    def test_tokens(self):
        specs = plan.parse_sequence('0, 3，2@0.4/-0.05r10; 4')
        self.assertEqual([s.level for s in specs], [0, 3, 2, 4])
        self.assertEqual((specs[2].track_y, specs[2].slope, specs[2].rpm), (.4, -.05, 10))

    def test_invalid_tokens_are_rejected(self):
        for text in ('', 'x', '5', '1@1.5', '1/0.2', '1r100', '0>3', '0 > 3'):
            with self.assertRaises(ValueError, msg=text):
                plan.parse_sequence(text)


class ScheduleTests(unittest.TestCase):
    def test_sequence_passes_move_right_to_left_on_near_straight_tracks(self):
        cfg = plan.PlanConfig(shape_mode='SEQUENCE', sequence='0, 3, 2', passes=5, track_mode='RANDOM',
                              slope_max=.1, seed=3)
        result = plan.build_plan(cfg)
        self.assertEqual(len(result['passes']), 5)
        self.assertEqual([p['level'] for p in result['passes']], [0, 3, 2, 0, 3])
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

    def test_level_fixed_in_view_and_changes_only_between_passes(self):
        result = plan.build_plan(plan.PlanConfig(shape_mode='RANDOM', level_min=0, level_max=4, passes=6, seed=5))
        for entry in result['passes']:
            levels = {plan.state_at(result, t)['level'] for t in np.linspace(entry['t_enter'], entry['t_exit'], 40)}
            self.assertEqual(levels, {entry['level']})
        self.assertGreater(len({entry['level'] for entry in result['passes']}), 1)
        first, second = result['passes'][:2]
        self.assertGreater(first['u_enter'], result['aspect'])
        gap = (first['t_exit'] + second['t_enter']) / 2
        self.assertFalse(plan.state_at(result, gap)['visible'])

    def test_tip_sway_is_small_and_confined_to_the_tip(self):
        result = plan.build_plan(plan.PlanConfig(level=2, passes=1, tip_sway=.004, tip_sway_hz=2))
        entry = result['passes'][0]
        sways = [plan.state_at(result, t)['tip_sway'] for t in np.linspace(entry['t_enter'], entry['t_exit'], 200)]
        self.assertLessEqual(max(abs(value) for value in sways), .004 + 1e-12)
        self.assertGreater(max(sways) - min(sways), .004)
        profile = shapes.sway_profile(np.array([0.0, shapes.TIP_SWAY_LENGTH / 2, shapes.TIP_SWAY_LENGTH, .5]))
        np.testing.assert_allclose(profile, [1.0, .5, 0.0, 0.0])
        with self.assertRaises(ValueError):
            plan.build_plan(plan.PlanConfig(tip_sway=plan.MAX_TIP_SWAY * 2))

    def test_climb_profiles(self):
        steps = [plan.climb_profile('STEP', 2, p) for p in (-.01, .1, .5, .9, 1.0)]
        self.assertEqual(steps, [0.0, .5, 1.0, .5, 0.0])
        self.assertEqual({plan.climb_profile('STEP', 1, p) for p in np.linspace(0, .999, 30)}, {1.0})
        teeth = [plan.climb_profile('SAWTOOTH', 2, p) for p in (.0, .25, .49, .5, .75)]
        np.testing.assert_allclose(teeth, [0.0, .5, .98, 0.0, .5])

    def test_climb_near_the_centre_line_within_the_pixel_range(self):
        base = plan.PlanConfig(shape_mode='RANDOM', track_mode='RANDOM', passes=12, seed=4)
        cfg = plan.PlanConfig(**{**base.__dict__, 'climb': True, 'climb_px_min': 10, 'climb_px_max': 40,
                                 'climb_shape': 'SAWTOOTH', 'climb_count': 3})
        plain, climbed = plan.build_plan(base), plan.build_plan(cfg)
        self.assertEqual([p['level'] for p in plain['passes']], [p['level'] for p in climbed['passes']])
        signs = set()
        for entry in climbed['passes']:
            pixels = abs(entry['climb']) * plan.CLIMB_REFERENCE_PX
            self.assertTrue(10 - 1e-6 <= pixels <= 40 + 1e-6, pixels)
            signs.add(entry['climb'] > 0)
            offsets = []
            for t in np.linspace(entry['t_enter'], entry['t_exit'], 400):
                state = plan.state_at(climbed, t)
                offsets.append(state['climb'])
                self.assertGreaterEqual(state['tip_v'], plan.TRACK_MIN_V - 1e-9)
                self.assertLessEqual(state['tip_v'], plan.TRACK_MAX_V + 1e-9)
                if abs(state['tip_u'] - climbed['aspect'] / 2) > .2 * climbed['aspect'] + 1e-6:
                    self.assertEqual(state['climb'], 0.0)
            self.assertAlmostEqual(max(map(abs, offsets)), abs(entry['climb']), delta=abs(entry['climb']) * .05)
        self.assertEqual(signs, {True, False})
        up = plan.build_plan(plan.PlanConfig(**{**cfg.__dict__, 'climb_direction': 'UP'}))
        self.assertTrue(all(entry['climb'] < 0 for entry in up['passes']))
        with self.assertRaises(ValueError):
            plan.build_plan(plan.PlanConfig(climb=True, climb_px_max=plan.MAX_CLIMB_PX + 1))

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


class RecordingTests(unittest.TestCase):
    def test_concat_keeps_segments_between_passes(self):
        first = plan.build_plan(plan.PlanConfig(level=0, passes=3, tip_sway=.004))
        second = plan.build_plan(plan.PlanConfig(level=3, passes=3, rpm=8, tip_sway=0.0))
        joined = plan.concat_plans([first, second])
        self.assertEqual(joined['frames'], first['frames'] + second['frames'])
        self.assertEqual(len(joined['passes']), 6)
        self.assertEqual([s['frame_start'] for s in joined['segments']], [1, first['frames'] + 1])
        self.assertEqual([p['index'] for p in joined['passes']], list(range(6)))
        boundary = plan.frame_time(joined, first['frames'] + 1)
        self.assertFalse(plan.state_at(joined, boundary)['visible'])
        self.assertFalse(plan.state_at(joined, boundary - 1 / joined['fps'])['visible'])
        late = joined['passes'][4]
        state = plan.state_at(joined, late['t_center'])
        self.assertEqual(state['level'], 3.0)
        self.assertEqual(state['tip_sway'], 0.0)
        reference = plan.state_at(second, second['passes'][1]['t_center'])
        self.assertAlmostEqual(state['tip_u'], reference['tip_u'], places=4)

    def test_background_choice(self):
        self.assertEqual([plan.background_index(i, 2, 'SEQUENCE') for i in range(4)], [0, 1, 0, 1])
        self.assertEqual(plan.background_index(5, 3, 'FIXED', fixed=2), 2)
        draws = [plan.background_index(i, 2, 'RANDOM', seed=4) for i in range(40)]
        self.assertEqual(draws, [plan.background_index(i, 2, 'RANDOM', seed=4) for i in range(40)])
        self.assertEqual(set(draws), {0, 1})
        result = plan.build_plan(plan.PlanConfig(passes=3))
        gap = (result['passes'][0]['t_exit'] + result['passes'][1]['t_enter']) / 2
        self.assertEqual(plan.pass_at_or_after(result, gap), 1)
        self.assertEqual(plan.pass_at_or_after(result, 1e6), 2)


class TextureTests(unittest.TestCase):
    def test_textures_are_deterministic_rgb(self):
        first = textures.ground(96, 54, seed=4)
        self.assertEqual(first.shape, (54, 96, 3))
        self.assertEqual(first.dtype, np.uint8)
        np.testing.assert_array_equal(first, textures.ground(96, 54, seed=4))
        self.assertEqual(textures.tower(64, 16, seed=1).shape, (16, 64, 3))


if __name__ == '__main__':
    unittest.main()
