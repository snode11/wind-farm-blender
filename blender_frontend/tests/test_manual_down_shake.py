"""Export shake samples and the rotor-driven blade-passing phase of live Down cameras."""
import math
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def motion(frontend_module, stub_module):
    stub_module('bpy_extras.io_utils', ExportHelper=type('ExportHelper', (), {}),
                ImportHelper=type('ImportHelper', (), {}))
    return frontend_module('wfrl_blender.manual_down_motion')


@pytest.mark.parametrize(('rpm', 'time_s', 'expected'), [
    (0, 1.0, ('0x0.0p+0', '0x0.0p+0')),
    (9, 0.0, ('0x1.c52f0bcdd5924p-3', '0x1.fbffc40177773p-5')),
    (10, 37 / 60, ('-0x1.aeed58e663e37p-3', '-0x1.cd9c0f9394859p-6')),
    (12, 23.125, ('0x1.da9d363b80a00p-2', '0x1.dbc9a6e9b1ed4p-4')),
    (14, 8.23, ('-0x1.f7d486b674381p-3', '-0x1.a702ac10a232bp-2')),
    (20, 8.23, ('-0x1.f7d486b674381p-3', '-0x1.a702ac10a232bp-2')),
])
def test_export_shake_is_bit_exact(motion, rpm, time_s, expected):
    assert tuple(value.hex() for value in motion.shake_signal(rpm, time_s, 7)) == expected


def test_live_tilt_step_on_rpm_change_is_bounded_by_one_steady_frame(motion, monkeypatch):
    dt, change_time = 1 / 60, 15.25
    steady_rpm = 12.0
    # Align the rotor with a steady 12 RPM reference at the start of the sampled frame.
    entry = SimpleNamespace(turbine_id='T1', running=True, rpm=10.0,
                            azimuth_deg=(steady_rpm * 6 * change_time) % 360)
    scene = SimpleNamespace(wfrl_manual_camera_shake=True, wfrl_manual_turbines=[entry], as_pointer=lambda: 1)
    camera = MagicMock()
    camera.get.return_value = None
    monkeypatch.setattr(motion, '_scene_cameras', lambda _: {'T1': [camera]})
    monkeypatch.setattr(motion, 'min_shake_tilt', lambda *_: -math.inf)
    motion.live_shake_update(scene, 0.0)
    state = motion._LIVE_SHAKE[scene.as_pointer()]
    seed = hash((state['seed'], entry.turbine_id))

    def normalized_tilt(now):
        assert motion.live_shake_update(scene, now)
        tilt, pan = motion.Matrix.Rotation.call_args_list[-2:]
        assert (tilt.args[2], pan.args[2]) == ('X', 'Y')
        return math.degrees(tilt.args[0]) / state['amp'][entry.turbine_id]

    before = normalized_tilt(change_time)
    entry.rpm = steady_rpm
    entry.azimuth_deg += steady_rpm * 6 * dt
    after = normalized_tilt(change_time + dt)

    steady_amp = motion.shake_amplitude(steady_rpm)
    steady = [motion.shake_signal(steady_rpm, t, seed)[0] / steady_amp for t in (change_time, change_time + dt)]
    tolerance = 1e-12  # absolute, in units of shake amplitude
    assert (before, after) == pytest.approx(steady, rel=0, abs=tolerance)
    assert abs(after - before) <= abs(steady[1] - steady[0]) + tolerance


def test_live_blade_passing_phase_repeats_every_120_degrees(motion):
    def shape(azimuth):
        return motion._shake_shape(12, 3.4, 7, azimuth_deg=azimuth)

    first = shape(17.5)
    assert shape(137.5) == pytest.approx(first, rel=0, abs=1e-12)
    assert shape(77.5) != pytest.approx(first, rel=0, abs=1e-12)
