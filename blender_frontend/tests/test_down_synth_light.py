"""Down synth preset transitions and projected weather motion."""
from types import SimpleNamespace

import numpy as np
import pytest


@pytest.mark.parametrize('preset', ('CLEAR', 'OVERCAST', 'RAIN', 'HEAVY_RAIN', 'FOG', 'DUST', 'SNOW',
                                    'DUSK', 'NIGHT', 'NIGHT_IR', 'NIGHT_FILL'))
def test_preset_resets_color_angle_and_daylight_spots(frontend_module, preset):
    synth = frontend_module('wfrl_blender.down_synth.scene')

    class Settings(dict):
        fog_color = (1, 0, 1)
        rain_angle_deg = -35
        ir_mode = preset not in ('NIGHT_IR', 'NIGHT_FILL')

    settings = Settings()
    settings.spots = [SimpleNamespace(enabled=flag, intensity=i + .5) for i, flag in enumerate((True, False, True))]
    synth.apply_preset(settings, preset)
    night = preset in ('DUSK', 'NIGHT', 'NIGHT_IR', 'NIGHT_FILL')
    assert [s.enabled for s in settings.spots] == ([True, False, True] if night else [False] * 3)
    assert [s.intensity for s in settings.spots] == [.5, 1.5, 2.5]
    r, g, b = settings.fog_color
    if preset == 'DUST':
        assert r > g > b
    elif preset == 'SNOW':
        assert .7 < r < g < b
    else:
        assert r == g == b
    assert settings.rain_angle_deg == 12
    assert settings.ir_mode == (preset in ('NIGHT_IR', 'NIGHT_FILL'))


@pytest.mark.parametrize('point', [(1.34, .21), (-.6, 1.3)])
def test_nadir_rain_and_snow_move_and_shorten_towards_point(frontend_module, monkeypatch, point):
    synth = frontend_module('wfrl_blender.down_synth.scene')
    settings = SimpleNamespace(precip_mode='NADIR', rain=.05, snow=.06, lens_drops=0, weather_seed=3,
                               nadir_u=point[0], nadir_v=point[1])
    scene = SimpleNamespace(wfrl_synth=settings)
    aspect = 16 / 9
    quads = {}

    def capture(obj, slots, centers, half_w, half_h, angle, z, aspect):
        quads[obj.name] = centers, half_h, angle

    monkeypatch.setattr(synth, 'obj', lambda sc, key: SimpleNamespace(name=key, active_material=None))
    monkeypatch.setattr(synth, '_quad_update', capture)
    monkeypatch.setattr(synth, '_set_value', lambda *args: None)
    synth._weather_update(scene, 0, aspect)
    first = quads.copy()
    synth._weather_update(scene, .01, aspect)
    for key in ('Rain', 'Snow'):
        centers, lengths, angles = first[key]
        next_centers, next_lengths, _ = quads[key]
        toward = np.asarray(point) - centers
        axis = np.column_stack((-np.sin(angles), np.cos(angles)))
        distance = np.linalg.norm(toward, axis=1)
        np.testing.assert_allclose(axis, toward / distance[:, None], atol=1e-10)
        delta = next_centers - centers
        along = (delta * axis).sum(axis=1)
        assert np.all(along > 0)
        np.testing.assert_allclose(delta, along[:, None] * axis, atol=1e-10)
        np.testing.assert_allclose(next_lengths / lengths, (distance - along) / distance, atol=1e-10)
