"""T1 Down synthetic view: outlines, sequence parsing and pass scheduling."""
import json
import math
import unittest

import numpy as np
import pytest

from wfrl_blender.down_synth import geometry, plan, shapes, textures


def _linear_lookups(schedule, t):
    passes = schedule['passes']
    after = next((p['index'] for p in passes if t <= p['t_exit'] and t < plan._segment_window(schedule, p)[1]),
                 passes[-1]['index'] if passes else 0)
    for p in passes:
        if p['t_enter'] <= t <= p['t_exit']:
            start, end = plan._segment_window(schedule, p)
            if not start <= t < end:
                continue
            u, v, sway, climb = plan.pass_pose(schedule, p, t)
            return dict(visible=True, time_s=t, pass_index=p['index'], tip_u=u, tip_v=v, level=p['level'],
                        tip_sway=sway, climb=climb, progress=(p['u_enter'] - u) / (p['u_enter'] - p['u_exit']),
                        rpm=p['rpm']), after
    return dict(visible=False, time_s=t, pass_index=None, tip_u=None, tip_v=None, level=None,
                tip_sway=None, climb=None, progress=None, rpm=None), after


def _check_time_lookups(schedule):
    boundaries = {0., schedule['duration_s']}
    for p in schedule['passes']:
        boundaries.update((p['t_enter'], p['t_center'], p['t_exit']))
    for segment in schedule.get('segments', ()):
        boundaries.update((segment['t_start'], segment['frame_end'] / schedule['fps']))
    times = {math.nextafter(t, direction) for t in boundaries for direction in (-math.inf, math.inf)}
    times.update(boundaries, (plan.frame_time(schedule, frame) for frame in range(1, schedule['frames'] + 1)))
    saved = json.dumps(schedule)
    for current in (schedule, json.loads(saved)):
        index = plan.time_index(current)
        for t in times:
            expected = _linear_lookups(current, t)
            assert (plan.state_at(current, t), plan.pass_at_or_after(current, t)) == expected
            assert (plan.state_at(current, t, index), plan.pass_at_or_after(current, t, index)) == expected
        assert json.dumps(current) == saved


@pytest.mark.parametrize('seed', [1, 13, 47])
def test_time_index_random_schedule(seed):
    schedule = plan.build_plan(plan.PlanConfig(passes=9, shape_mode='RANDOM', rpm_mode='RANDOM', track_mode='RANDOM',
                                               climb=True, climb_shape='SAWTOOTH', seed=seed))
    _check_time_lookups(schedule)


def test_time_index_at_segment_cuts_and_empty_segments():
    def segment(seconds, **kwargs):
        return plan.build_plan(plan.PlanConfig(fps=30, length_mode='DURATION', duration_s=seconds, **kwargs))

    first, empty, last = segment(.55), segment(.1), segment(.25, lead_in_s=0, level=4)
    joined = plan.concat_plans([first, last, empty, last])
    cut = joined['segments'][1]['t_start']
    assert joined['passes'][0]['t_exit'] == cut == joined['passes'][1]['t_enter']
    assert empty['passes'] == []
    _check_time_lookups(empty)
    _check_time_lookups(joined)


@pytest.mark.parametrize(('lead', 'rpm', 'span', 'ordered_enters', 'ordered_exits'),
                         [(-.15, 40, 1, True, False), (-.4, 12, 30, False, True), (-1, 12, 30, False, False)])
def test_time_index_unordered_join(lead, rpm, span, ordered_enters, ordered_exits, monkeypatch):
    first = plan.build_plan(plan.PlanConfig(fps=30, length_mode='DURATION', duration_s=.55))
    second = plan.build_plan(plan.PlanConfig(fps=30, passes=2, level=4, lead_in_s=lead, rpm=rpm, span_deg=span))
    joined = plan.concat_plans([first, second])
    left, right = joined['passes'][:2]
    assert (left['t_enter'] <= right['t_enter'], left['t_exit'] <= right['t_exit']) == (ordered_enters, ordered_exits)
    monkeypatch.setattr(plan, 'bisect_left', lambda *a, **kw: pytest.fail('unordered plan used binary search'))
    _check_time_lookups(joined)


def test_time_index_bisects_without_scanning_a_long_gap(monkeypatch):
    schedule = plan.build_plan(plan.PlanConfig(passes=3000))
    starts = []
    bisect = plan.bisect_left

    def record_start(*args, **kwargs):
        start = bisect(*args, **kwargs)
        starts.append(start)
        return start

    class QueryTime(float):
        comparisons = 0

        def __ge__(self, other):
            self.comparisons += 1
            return super().__ge__(other)

        def __le__(self, other):
            self.comparisons += 1
            return super().__le__(other)

    monkeypatch.setattr(plan, 'bisect_left', record_start)
    index = plan.time_index(schedule)
    for i in (2, 2999):
        t = QueryTime(schedule['passes'][i]['t_enter'] - .01)
        assert not plan.state_at(schedule, t, index)['visible']
        assert plan.pass_at_or_after(schedule, t, index) == i
        assert t.comparisons < 40
    assert starts == [2, 2, 2999, 2999]


def test_frame_records_shares_one_index_with_rolling_readout(frontend_module, monkeypatch):
    export = frontend_module('wfrl_blender.down_synth.export')
    schedule = plan.build_plan(plan.PlanConfig(passes=2))
    built, used = [], []
    build, lookup = plan.time_index, plan.state_at

    def build_index(current):
        assert current is schedule
        built.append(build(current))
        return built[-1]

    def state_at(current, t, index=None):
        used.append(index)
        return lookup(current, t, index)

    monkeypatch.setattr(plan, 'time_index', build_index)
    monkeypatch.setattr(plan, 'state_at', state_at)
    records = list(export.frame_records(schedule, 64, 36, schedule['aspect'], 50))
    assert len(built) == 1 and built[0] is not None
    assert len(used) > len(records) == schedule['frames']
    assert all(index is built[0] for index in used)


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

    def test_extents_include_the_intersection_with_the_bottom_edge(self):
        grid, left, right = shapes.outline(2.0)
        i = grid.searchsorted(.4965)
        bottom = (grid[i - 1] + grid[i]) / 2
        expected = -(left[i - 1] + left[i]) / 2, (right[i - 1] + right[i]) / 2
        self.assertGreater(expected[0], -left[:i].min())
        self.assertGreater(expected[1], right[:i].max())
        np.testing.assert_allclose(shapes.extents(2.0, 1.0 - bottom), expected, rtol=0, atol=1e-12)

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

    def test_decimal_forms_in_each_field(self):
        specs = plan.parse_sequence('.5, 0., +.5@.5/-.05r.5')
        self.assertEqual([s.level for s in specs], [.5, 0., .5])
        self.assertEqual((specs[2].track_y, specs[2].slope, specs[2].rpm), (.5, -.05, .5))

    def test_decimal_forms_use_the_field_limits(self):
        for token, message in (('-.05', '形态值'), ('0@-.05', '轨迹高度'), ('0/+.5', '轨迹斜率'),
                               ('0r.49', '转速'), ('.', '无法识别'), ('+.', '无法识别')):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, message):
                plan.parse_sequence(token)

    def test_invalid_tokens_are_rejected(self):
        for text in ('', 'x', '5', '1@1.5', '1/0.2', '1r100', '0>3', '0 > 3'):
            with self.assertRaises(ValueError, msg=text):
                plan.parse_sequence(text)


class ScheduleTests(unittest.TestCase):
    def test_pass_endpoints_clear_every_row_of_the_blade(self):
        tracks = (
            dict(track_y=.55, tip_sway=0),
            dict(track_y=.41, track_slope=.1, climb=True, climb_direction='UP', tip_sway=.02, seed=51),
            dict(track_y=.79, track_slope=-.1, climb=True, climb_direction='DOWN', climb_shape='SAWTOOTH',
                 climb_count=3, tip_sway=.02, seed=26),
            dict(track_y=.7, track_slope=-.1, tip_sway=0),
            dict(track_y=.97, tip_sway=.02, seed=26),
            dict(track_y=.256, rpm=40, span_deg=1, tip_sway=0),
            dict(track_y=.77, track_slope=.1, rpm=.5, span_deg=90, tip_sway=0),
        )
        for level in shapes.LEVELS:
            for track in tracks:
                cfg = plan.PlanConfig(level=level, passes=1, climb_px_min=200, climb_px_max=200,
                                      climb_width=1, tip_sway_hz=0, **track)
                result = plan.build_plan(cfg)
                entry = result['passes'][0]
                for event in ('t_enter', 't_exit'):
                    with self.subTest(level=level, track=track, event=event):
                        state = plan.state_at(result, entry[event])
                        self.assertTrue(state['visible'])
                        left, right, rows = geometry.blade_outline(state, cfg.aspect)
                        top, bottom = max(0.0, rows[0]), min(1.0, rows[-1])
                        self.assertLess(top, bottom)
                        visible_rows = np.r_[top, rows[(rows > top) & (rows < bottom)], bottom]
                        if event == 't_enter':
                            clearance = np.interp(visible_rows, rows, left).min() - cfg.aspect
                        else:
                            clearance = -np.interp(visible_rows, rows, right).max()
                        self.assertGreaterEqual(clearance, plan._EDGE_MARGIN)

    def test_standalone_plan_fields_for_a_right_to_left_pass(self):
        cfg = plan.PlanConfig(level=4, passes=1, tip_sway=0)
        self.assertEqual(plan.build_plan(cfg), dict(
            schema='wfrl.down_synth.plan.v2', aspect=2688 / 1520, fps=25, frames=30, duration_s=1.2,
            config=vars(cfg), passes=[dict(
                index=0, level=4.0, rpm=12.0, speed=4.244211, track_y=.55, slope=0.0,
                sway_phase=.134364, climb=0.0, climb_shape='STEP', climb_count=1, climb_width=.4,
                u_enter=1.854413, u_exit=-.623322, t_enter=.3, t_center=.528594, t_exit=.883792)]))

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

    def test_discrete_levels_choose_the_nearest_reference_when_the_interval_is_empty(self):
        for low, high, expected in ((1.1, 1.2, {1}), (1.9, 1.8, {2}), (1.25, 1.75, {1}), (.5, 2, {.5, 1, 2})):
            with self.subTest(low=low, high=high):
                cfg = plan.PlanConfig(shape_mode='RANDOM', discrete_levels=True, level_min=low, level_max=high,
                                      passes=20, seed=5)
                self.assertEqual({p['level'] for p in plan.build_plan(cfg)['passes']}, expected)

    def test_rounded_random_levels_and_speeds_stay_in_the_requested_interval(self):
        cases = ((1.001, 1.004, 12.006, 12.009, 1.001, 12.009),
                 (1.009, 1.006, 12.004, 12.001, 1.009, 12.001))
        for level_min, level_max, rpm_min, rpm_max, level, rpm in cases:
            cfg = plan.PlanConfig(shape_mode='RANDOM', level_min=level_min, level_max=level_max,
                                  rpm_mode='RANDOM', rpm_min=rpm_min, rpm_max=rpm_max)
            with self.subTest(cfg=cfg):
                self.assertEqual({(p['level'], p['rpm']) for p in plan.build_plan(cfg)['passes']}, {(level, rpm)})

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

    def test_rounded_tracks_with_and_without_climb_stay_within_both_limits(self):
        for track_y in (0.0, 1.0):
            for slope in (-.1, .07106):
                for direction in (None, 'UP', 'DOWN'):
                    with self.subTest(track_y=track_y, slope=slope, direction=direction):
                        cfg = plan.PlanConfig(passes=1, track_y=track_y, track_slope=slope, climb=bool(direction),
                                              climb_direction=direction or 'UP', climb_width=1,
                                              climb_px_min=76, climb_px_max=76)
                        entry = plan.build_plan(cfg)['passes'][0]
                        self.assertEqual(entry['track_y'], round(entry['track_y'], 4))
                        self.assertEqual(entry['slope'], round(slope, 4))
                        for u in (0, 1e-7, cfg.aspect - 1e-7, cfg.aspect):
                            v = plan.track_v(entry, u, cfg.aspect) + plan.climb_offset(entry, u, cfg.aspect)
                            self.assertGreaterEqual(v, plan.TRACK_MIN_V)
                            self.assertLessEqual(v, plan.TRACK_MAX_V)

    def test_rpm_limits_apply_to_fixed_random_and_sequence_values(self):
        for field in ('rpm', 'rpm_min', 'rpm_max'):
            for value in (0, .4999, 40.0001, float('nan'), float('inf'), None, 'abc'):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, '转速须在 0[.]5～40'):
                    plan.build_plan(plan.PlanConfig(**{field: value}))
        for token in ('1r0', '1r.4999', '1r40.0001'):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, '转速须在 0[.]5～40'):
                plan.build_plan(plan.PlanConfig(shape_mode='SEQUENCE', sequence=token))
        cfg = plan.PlanConfig(shape_mode='SEQUENCE', sequence='1r.5, 1r40', passes=2,
                              rpm_mode='RANDOM', rpm=.5, rpm_min=.5, rpm_max=40)
        self.assertEqual([p['rpm'] for p in plan.build_plan(cfg)['passes']], [.5, 40])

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

    def test_duration_pass_stops_at_join_before_next_lead_in(self):
        first = plan.build_plan(plan.PlanConfig(length_mode='DURATION', duration_s=2.3, rpm=12, level=0))
        second = plan.build_plan(plan.PlanConfig(passes=2, rpm=12, level=4))
        joined = plan.concat_plans([first, second])
        boundary = plan.frame_time(joined, joined['segments'][1]['frame_start'])
        self.assertEqual(boundary, 2.32)
        self.assertGreater(first['passes'][1]['t_exit'], 2.35)
        self.assertEqual(plan.state_at(first, 2.35)['pass_index'], 1)
        self.assertEqual(joined['passes'][1]['t_exit'], boundary)

        before = np.nextafter(boundary, -np.inf)
        self.assertEqual(plan.state_at(joined, before), plan.state_at(first, before))
        self.assertEqual(plan.pass_at_or_after(joined, before), 1)
        for time_s in (boundary, 2.35):
            with self.subTest(time_s=time_s):
                self.assertFalse(plan.state_at(joined, time_s)['visible'])
                self.assertEqual(plan.pass_at_or_after(joined, time_s), 2)
        entry = joined['passes'][2]
        self.assertEqual(plan.state_at(joined, entry['t_enter'])['level'], 4)
        self.assertEqual(plan.pass_at_or_after(joined, entry['t_enter']), 2)

    def test_duration_passes_meet_on_a_frame_and_stop_at_the_final_cut(self):
        first = plan.build_plan(plan.PlanConfig(fps=30, length_mode='DURATION', duration_s=.55))
        second = plan.build_plan(plan.PlanConfig(fps=30, length_mode='DURATION', duration_s=.25,
                                                 lead_in_s=0, level=4))
        joined = plan.concat_plans([first, second])
        boundary = plan.frame_time(joined, first['frames'] + 1)
        for time_s in (boundary, joined['segments'][1]['t_start']):
            self.assertEqual(plan.state_at(joined, time_s)['level'], 4)
            self.assertEqual(plan.pass_at_or_after(joined, time_s), 1)
        end = joined['frames'] / joined['fps']
        self.assertEqual(plan.state_at(joined, np.nextafter(end, -np.inf))['level'], 4)
        self.assertFalse(plan.state_at(joined, end)['visible'])
        self.assertFalse(plan.state_at(joined, joined['duration_s'])['visible'])
        self.assertEqual(plan.pass_at_or_after(joined, end), 1)

    def test_saved_nominal_exit_does_not_cover_an_empty_segment(self):
        first = plan.build_plan(plan.PlanConfig(length_mode='DURATION', duration_s=.5))
        empty = plan.build_plan(plan.PlanConfig(length_mode='DURATION', duration_s=.2))
        last = plan.build_plan(plan.PlanConfig(passes=1))
        joined = plan.concat_plans([first, empty, last])
        joined['passes'][0]['t_exit'] = first['passes'][0]['t_exit']
        self.assertEqual(empty['passes'], [])
        for segment in joined['segments'][1:]:
            self.assertFalse(plan.state_at(joined, segment['t_start'])['visible'])
            self.assertEqual(plan.pass_at_or_after(joined, segment['t_start']), 1)

    def test_rejoining_preserves_the_inner_cut_and_sway(self):
        first = plan.build_plan(plan.PlanConfig(length_mode='DURATION', duration_s=.55))
        second = plan.build_plan(plan.PlanConfig(passes=1, lead_in_s=0, level=4, tip_sway=0.0, tip_sway_hz=3))
        joined = plan.concat_plans([first, second])
        prefix = plan.build_plan(plan.PlanConfig(length_mode='DURATION', duration_s=.04))
        nested = plan.concat_plans([prefix, joined])
        boundary = plan.frame_time(nested, prefix['frames'] + first['frames'] + 1)
        flat = plan.concat_plans([prefix, first, second])
        self.assertEqual(nested['segments'], flat['segments'])
        self.assertEqual(nested['passes'], flat['passes'])
        self.assertEqual(plan.state_at(nested, np.nextafter(boundary, -np.inf))['pass_index'], 0)
        self.assertEqual(plan.state_at(nested, boundary)['level'], 4)
        self.assertEqual(plan.pass_at_or_after(nested, boundary), 1)
        last = nested['passes'][-1]
        self.assertEqual(last['tip_sway_hz'], 3)
        self.assertEqual(plan.state_at(nested, last['t_center'])['tip_sway'], 0.0)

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
