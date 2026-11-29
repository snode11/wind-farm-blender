"""Down camera exposure, projected particle velocity and repeatable lens-drop tracks."""
from types import SimpleNamespace

import numpy as np
import pytest


@pytest.fixture
def weather(frontend_module, monkeypatch):
    synth = frontend_module('wfrl_blender.down_synth.scene')
    settings = SimpleNamespace(weather_seed=7, rain=.05, snow=.06, lens_drops=0., precip_mode='SCREEN',
                               rain_angle_deg=31, nadir_u=1.34, nadir_v=.21)
    camera = SimpleNamespace(fps=25, fps_base=1., motion_blur_shutter=.5, use_motion_blur=False)
    scene = SimpleNamespace(wfrl_synth=settings, render=camera)
    quads = {}
    monkeypatch.setattr(synth, 'obj', lambda sc, key: SimpleNamespace(name=key, active_material=None))
    monkeypatch.setattr(synth, '_set_value', lambda *args: None)

    def capture(obj, slots, centers, half_w, half_h, angle, z, aspect):
        quads[obj.name] = (centers, half_w, half_h, angle)

    monkeypatch.setattr(synth, '_quad_update', capture)

    def sample(time):
        synth._weather_update(scene, time, 16 / 9)
        return quads.copy()

    return settings, camera, sample


@pytest.mark.parametrize('mode', ('SCREEN', 'NADIR'))
def test_exposure_follows_projected_velocity_in_both_directions(weather, mode):
    settings, camera, sample = weather
    settings.precip_mode = mode
    tick = 1e-6
    before, after = sample(-tick), sample(tick)
    current = sample(0)
    for kind in ('Rain', 'Snow'):
        velocity = (after[kind][0] - before[kind][0]) / (2 * tick)
        speed = np.linalg.norm(velocity, axis=1)
        _, half_w, half_h, angle = current[kind]
        axis = np.stack(np.broadcast_arrays(-np.sin(angle), np.cos(angle)), axis=-1)
        np.testing.assert_allclose(velocity, speed[:, None] * axis, rtol=1e-6, atol=1e-8)
        travel = speed * .5 / 25
        expected = np.maximum(.004, travel) if kind == 'Rain' else 2 * half_w + travel
        np.testing.assert_allclose(2 * half_h, expected, atol=1e-9)


@pytest.mark.parametrize('mode', ('SCREEN', 'NADIR'))
def test_shutter_fps_and_minimum_length(weather, mode):
    settings, camera, sample = weather
    settings.precip_mode = mode
    initial = sample(0)
    camera.motion_blur_shutter = 1.
    doubled = sample(0)
    for kind in ('Rain', 'Snow'):
        width = initial[kind][1] if kind == 'Snow' else 0
        above_floor = (initial[kind][2] > .002) if kind == 'Rain' else slice(None)
        np.testing.assert_allclose((doubled[kind][2] - width)[above_floor],
                                   (2 * (initial[kind][2] - width))[above_floor])
        np.testing.assert_array_equal(doubled[kind][0], initial[kind][0])
    camera.use_motion_blur = True
    camera.fps, camera.fps_base = 100, 2.
    for kind in ('Rain', 'Snow'):
        np.testing.assert_array_equal(sample(0)[kind][2], initial[kind][2])
    camera.fps, camera.fps_base, camera.motion_blur_shutter = 120, 1., .05
    np.testing.assert_array_equal(2 * sample(0)['Rain'][2], np.full_like(initial['Rain'][2], .004))


def test_lens_drop_slide_rebirth_and_scrubbing(weather):
    settings, _, sample = weather
    settings.lens_drops = 1
    centers, radius, _, _ = sample(0)['Drops']
    next_centers = sample(.01)['Drops'][0]
    speeds = (next_centers[:, 1] - centers[:, 1]) / .01
    assert np.all((speeds > .025) & (speeds < .04))
    np.testing.assert_array_equal(next_centers[:, 0], centers[:, 0])
    later, next_radius, _, _ = sample(36)['Drops']
    assert np.all(later[:, 0] != centers[:, 0]) and np.all(next_radius != radius)
    later_speed = (sample(36.01)['Drops'][0][:, 1] - later[:, 1]) / .01
    assert np.all(abs(later_speed - speeds) > 1e-9)
    phases = 36 * np.random.default_rng(settings.weather_seed + 2).random(len(centers))
    birth = 36 - phases[0]
    assert sample(birth - .01)['Drops'][0][0, 1] > 1
    reborn, _, half_h, _ = sample(birth + .01)['Drops']
    assert -half_h[0] < reborn[0, 1] < 0
    np.testing.assert_array_equal(sample(0)['Drops'][0], centers)
    settings.lens_drops = .25
    np.testing.assert_array_equal(sample(0)['Drops'][0], centers[:10])
    settings.weather_seed += 1
    assert not np.array_equal(sample(0)['Drops'][0], centers[:10])


def test_lens_drop_density_preserves_first_sixteen_tracks(weather):
    settings, _, sample = weather
    for time in (0., 3.25, 35.9, 36.1, 72., -4.):
        settings.lens_drops = .4
        small = sample(time)['Drops']
        settings.lens_drops = .8
        large = sample(time)['Drops']
        assert len(small[0]) == 16 and len(large[0]) == 32
        for original, expanded in zip(small[:3], large[:3]):
            np.testing.assert_array_equal(original, expanded[:16])
