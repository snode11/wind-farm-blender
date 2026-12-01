import json
import numpy as np
import pytest
from scripts.lidar import compare_tower_numerics as audit
from test_gs_tower_runs import channels_text, make_run


def test_metrics_known_difference_and_nonfinite():
    result = audit.metrics([1., 2.], [1.03, 2.04])
    assert result['rms_difference'] == pytest.approx(np.sqrt(.00125))
    assert result['max_absolute_difference'] == pytest.approx(.04)
    with pytest.raises(ValueError, match='Invalid'):
        audit.metrics([1., 2.], [1., np.nan])


def test_vector_tower_limit_and_input_identity(tmp_path):
    names = ['YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt', 'YawBrRDxt', 'YawBrRDyt', 'YawBrRDzt',
             'TTDspFA', 'TTDspSS', 'RotSpeed', 'GenPwr', 'YawPzn', 'Azimuth']
    names += [f'{p}{i}' for p in ('OoPDefl', 'IPDefl', 'BlPitch') for i in (1, 2, 3)]
    data = dict.fromkeys(names, 1.)
    times = np.linspace(117, 177, 2401)
    base = make_run(tmp_path, 'base', body=channels_text(times, data))
    # Each axis is below 1 cm, but the 3D norm exceeds the RMS limit.
    for key in ('YawBrTDxt', 'YawBrTDyt', 'YawBrTDzt'):
        data[key] += .009
    probes = [base, make_run(tmp_path, 'refined', dt=.003125, body=channels_text(times, data))]
    result = audit.compare_runs(*probes)
    assert not result['passed']
    assert result['turbines'][0]['checks']['tower_max']
    assert not result['turbines'][0]['checks']['tower_rms']
    report = json.loads(probes[1].read_bytes())
    report['wind_sha256'] = 'different'
    probes[1].write_text(json.dumps(report))
    with pytest.raises(ValueError, match='inputs'):
        audit.compare_runs(*probes)
