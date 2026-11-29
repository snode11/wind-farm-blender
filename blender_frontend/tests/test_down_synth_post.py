"""Down synth calibration of shot variance and the independent read-noise floor."""
import math

import pytest

from wfrl_blender.down_synth import post


@pytest.mark.parametrize(('noise', 'requested_read', 'read'), [
    (0, .01, 0), (.02, .01, .0036), (.25, 0, 0), (.28, .008, .008),
])
def test_noise_budget_at_black_and_middle_grey(noise, requested_read, read):
    k, variance = post.sensor_variance(noise, requested_read)
    assert k >= 0
    assert math.sqrt(variance) == pytest.approx(read)
    assert math.sqrt(.18 * k + variance) == pytest.approx(.18 * noise)


def test_all_presets_preserve_middle_grey_rms(frontend_module):
    synth = frontend_module('wfrl_blender.down_synth.scene')
    amplitudes = dict(CLEAR=.039, OVERCAST=.045, RAIN=.056, HEAVY_RAIN=.06, FOG=.03, DUST=.04,
                      SNOW=.04, DUSK=.125, NIGHT=.280, NIGHT_FILL=.167, NIGHT_IR=.329)
    assert amplitudes.keys() == synth.PRESETS.keys()
    floors = {}
    for name, amplitude in amplitudes.items():
        values = synth.PRESETS[name]
        k, variance = post.sensor_variance(values['noise'], values['read_noise'])
        assert k > 0 and variance > 0
        assert math.sqrt(.18 * k + variance) == pytest.approx(.18 * amplitude / math.sqrt(3), rel=4e-6)
        floors[name] = values['read_noise']
    night = ('DUSK', 'NIGHT', 'NIGHT_FILL', 'NIGHT_IR')
    assert max(v for name, v in floors.items() if name not in night) < min(floors[name] for name in night)
