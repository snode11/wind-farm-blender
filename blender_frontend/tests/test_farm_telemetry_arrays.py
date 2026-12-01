"""Telemetry interpolation retains validated arrays and package identity."""
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from wfrl_blender import farm_flex


class Scene(dict):
    wfrl_channel_telemetry = True

    def as_pointer(self):
        return id(self)


@pytest.fixture
def telemetry(tmp_path):
    times = np.array([0., 1., 2.])
    manifest = {'files': {'geometry.npz': 'geometry-digest', 'telemetry.json': 'digest'}}
    payload = {
        'schema': 'wfrl.farm-telemetry.v1',
        'geometry_sha256': 'geometry-digest',
        'times': times.tolist(),
        'turbines': {'T1': {
            'power': {'values': [0, 4, 2], 'unit': 'kW', 'source_channel': 'GenPwr'},
            'load': {'values': [-1.25, 0., 2.5], 'unit': 'kN', 'source_channel': 'Load'},
        }},
        'sources': {'T1': {'sha256': 'source-digest'}},
    }
    path = tmp_path / 'telemetry.json'
    path.write_text(json.dumps(payload))
    return tmp_path, manifest, times, {'T1': object()}, payload


def load_fixture(telemetry):
    path, manifest, times, readers, _payload = telemetry
    return farm_flex._read_telemetry(path, manifest, times, readers)


def test_bundled_interpolation_matches_source_lists():
    path = farm_flex.default_package()
    manifest = json.loads((path / 'manifest.json').read_text())
    source = json.loads((path / 'telemetry.json').read_text())
    with np.load(path / 'geometry.npz', allow_pickle=False) as geometry:
        times = geometry['times'].copy()
    loaded = farm_flex._read_telemetry(path, manifest, times, manifest['turbine_ids'])
    query = np.r_[times, (times[:-1] + times[1:]) / 2, times[0] - 1, times[-1] + 1]
    for tid, channels in loaded['turbines'].items():
        for name, record in channels.items():
            values = record['values']
            original = source['turbines'][tid][name]
            assert isinstance(values, np.ndarray)
            assert values.dtype == np.dtype(float)
            np.testing.assert_array_equal(values, original['values'])
            np.testing.assert_array_equal(
                np.interp(query, times, values), np.interp(query, times, original['values']))
            assert record['unit'] == original['unit']
            assert record['source_channel'] == original['source_channel']


@pytest.mark.parametrize('values', [[1., 2.], [[1.], [2.], [3.]], [1., float('nan'), 3.],
                                   [1., float('inf'), 3.], [1., -float('inf'), 3.]])
def test_invalid_samples_are_rejected(telemetry, values):
    path, _manifest, _times, _readers, payload = telemetry
    payload['turbines']['T1']['power']['values'] = values
    (path / 'telemetry.json').write_text(json.dumps(payload))
    with pytest.raises(ValueError, match='Invalid telemetry samples'):
        load_fixture(telemetry)


@pytest.mark.parametrize('values', [['1', '2', '3'], [None, 2., 3.]])
def test_conversion_does_not_accept_nonnumeric_samples(telemetry, values):
    path, _manifest, _times, _readers, payload = telemetry
    payload['turbines']['T1']['power']['values'] = values
    (path / 'telemetry.json').write_text(json.dumps(payload))
    with pytest.raises(TypeError):
        load_fixture(telemetry)


@pytest.mark.parametrize(('field', 'value'), [
    ('schema', 'unsupported'), ('geometry_sha256', 'other-geometry'),
    ('times', [0., 1.5, 2.]), ('turbines', {}),
])
def test_telemetry_identity_must_match_geometry(telemetry, field, value):
    path, _manifest, _times, _readers, payload = telemetry
    payload[field] = value
    (path / 'telemetry.json').write_text(json.dumps(payload))
    with pytest.raises(ValueError, match='Telemetry and geometry do not match'):
        load_fixture(telemetry)


def test_reload_replaces_arrays_and_unlisted_telemetry(telemetry):
    path, manifest, _times, _readers, payload = telemetry
    first = load_fixture(telemetry)
    first_values = first['turbines']['T1']['power']['values']
    payload['turbines']['T1']['power']['values'] = [7., 8., 9.]
    (path / 'telemetry.json').write_text(json.dumps(payload))
    second = load_fixture(telemetry)
    second_values = second['turbines']['T1']['power']['values']
    assert second_values is not first_values
    np.testing.assert_array_equal(first_values, [0., 4., 2.])
    np.testing.assert_array_equal(second_values, [7., 8., 9.])
    del manifest['files']['telemetry.json']
    assert load_fixture(telemetry) is None


def test_null_optional_telemetry_remains_absent(telemetry):
    (telemetry[0] / 'telemetry.json').write_text('null')
    assert load_fixture(telemetry) is None


def test_recording_reuses_arrays_when_seeking(telemetry, monkeypatch):
    from wfrl_blender import charts, clearance_replay

    _path, manifest, times, readers, payload = telemetry
    replay = object.__new__(farm_flex.FarmFlex)
    replay.telemetry = load_fixture(telemetry)
    replay.times, replay.manifest, replay.readers = times, manifest, readers
    replay.last_telemetry_frame = None
    samples = iter([1.5, .5])
    monkeypatch.setattr(clearance_replay, 'sample', lambda _scene: {'time_s': next(samples)})
    recorded, cleared, inputs = [], [], []
    monkeypatch.setattr(charts, 'record_farm', lambda *args, scene: recorded.append(args))
    monkeypatch.setattr(charts, 'clear', lambda *, scene: cleared.append(True))
    interpolate = np.interp

    def observe_interpolation(t, xp, fp):
        inputs.append(fp)
        return interpolate(t, xp, fp)

    monkeypatch.setattr(farm_flex.np, 'interp', observe_interpolation)
    scene = Scene()
    for _ in range(2):
        replay.record_telemetry(scene, np.zeros((1, 6)))
    arrays = [record['values'] for record in replay.telemetry['turbines']['T1'].values()]
    assert all(actual is expected for actual, expected in zip(inputs, arrays * 2, strict=True))
    assert cleared == [True]
    assert scene['wfrl_telemetry_time_s'] == .5
    for t, _pose, _manifest, extra in recorded:
        for name, original in payload['turbines']['T1'].items():
            assert extra['T1'][name] == {
                'value': float(interpolate(t, times, original['values'])),
                'unit': original['unit'], 'source_channel': original['source_channel'],
                'source_sha256': 'source-digest',
            }


def test_rewind_while_sampling_disabled_keeps_chart_and_export_on_the_same_timeline(monkeypatch):
    from wfrl_blender import charts, clearance_replay

    class Scene(dict):
        wfrl_channel_telemetry = True

        def as_pointer(self):
            return id(self)

    scene = Scene()
    replay = object.__new__(farm_flex.FarmFlex)
    replay.telemetry = None
    replay.readers = {'T1': object()}
    replay.manifest = {'status': 'REVIEW_ONLY', 'files': {'geometry.npz': 'fixture'},
                       'turbine_ids': ['T1']}
    replay.last_telemetry_frame = None
    now = [10.]
    monkeypatch.setattr(clearance_replay, 'sample', lambda _scene: {'time_s': now[0]})
    monkeypatch.setattr(charts, '_scene_histories', {})
    pose = np.zeros((1, 6))
    replay.record_telemetry(scene, pose)
    scene.wfrl_channel_telemetry = False
    now[0] = 2.
    replay.record_telemetry(scene, pose)
    scene.wfrl_channel_telemetry = True
    replay.record_telemetry(scene, pose)

    assert [point.time for point in charts.history_for(scene).points('T1', 'yaw')] == [2.]
    exported = charts.raw_history_for(scene).snapshot()
    records = next(series['records'] for series in exported['series'] if series['key'][-1] == 'yaw')
    assert [record['timestamp']['value'] for record in records] == [2.]


def test_package_loading_still_rejects_telemetry_checksum_mismatch(tmp_path, monkeypatch):
    files = {}
    for name in ('geometry.npz', 'data.json', 'source-surfaces.json', 'telemetry.json'):
        content = b'{}'
        (tmp_path / name).write_bytes(content)
        files[name] = hashlib.sha256(content).hexdigest()
    manifest = {'schema': 'wfrl.farm-flex-review.v1', 'status': 'REVIEW_ONLY',
                'turbine_ids': ['T1', 'T2', 'T3'], 'files': files}
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    (tmp_path / 'telemetry.json').write_text('{"changed": true}')
    api = SimpleNamespace(resolve_package=lambda path: (path, None))
    monkeypatch.setattr(farm_flex, 'dual_beam_api', lambda: api)
    with pytest.raises(ValueError, match='Farm package integrity mismatch: telemetry.json'):
        farm_flex._load_package(tmp_path)


@pytest.mark.parametrize(('units', 'values', 'expected'), [
    (['kW'], [4.], .004), (['MW', 'kW'], [1., 500.], 1.5),
    (['W'], [4000.], .004), (['hp'], [4.], None), (['MW', None], [1., 0.], None)])
def test_real_read_interpolation_chart_and_export_power_units(tmp_path, monkeypatch, units, values, expected):
    from wfrl_blender import charts, clearance_replay, history
    scene = Scene()
    times = np.array([0., 1.])
    ids = [f'T{i+1}' for i in range(len(units))]
    manifest = dict(status='REVIEW_ONLY', turbine_ids=ids, files={'geometry.npz': 'geometry', 'telemetry.json': 'telemetry'})
    payload = dict(schema='wfrl.farm-telemetry.v1', geometry_sha256='geometry', times=times.tolist(),
        turbines={tid: {} if unit is None else {'power':dict(values=[value,value],unit=unit,source_channel='GenPwr')}
                  for tid,unit,value in zip(ids,units,values)}, sources={tid:{'sha256':'source-'+tid} for tid in ids})
    (tmp_path/'telemetry.json').write_text(json.dumps(payload))
    active = object.__new__(farm_flex.FarmFlex)
    active.telemetry = farm_flex._read_telemetry(tmp_path, manifest, times, ids)
    active.times, active.manifest, active.readers, active.last_telemetry_frame = times, manifest, dict.fromkeys(ids), None
    monkeypatch.setattr(clearance_replay, 'sample', lambda s: {'time_s':.5})
    active.record_telemetry(scene, np.zeros((len(ids),6)))
    point = charts.history_for(scene).points(charts.FARM, 'power')[-1]
    assert point.value == pytest.approx(expected) if expected is not None else point.value is None
    doc = history.export_document(charts.raw_history_for(scene).snapshot())
    powers = {row['records'][-1]['turbine_id']: row['records'][-1]['data']
              for row in doc['series'] if row['key'][-1] == 'power'}
    for tid,unit in zip(ids,units):
        if unit is not None:
            assert powers[tid]['unit'] == unit
            assert powers[tid]['provenance']['source_sha256'] == 'source-'+tid
    if expected is not None:
        assert powers[None]['unit'] == 'MW' and powers[None]['value'] == pytest.approx(expected)
        assert [row['unit'] for row in powers[None]['provenance']['inputs']] == units
    else:
        assert None not in powers


def test_farm_power_segments_follow_input_source_digests(monkeypatch):
    from wfrl_blender import charts

    scene = Scene()
    monkeypatch.setattr(charts, '_scene_histories', {})
    manifest = dict(turbine_ids=['T1'], status='REVIEW_ONLY', source='FAST.Farm',
                    files={'geometry.npz': 'geometry'})
    for stamp, digest in enumerate(('file-a', 'file-a', 'file-b'), 1):
        extra = {'T1': {'power': dict(value=stamp, unit='MW', source_channel='GenPwr', source_sha256=digest)}}
        charts.record_farm(stamp, np.zeros((1, 6)), manifest, extra, scene=scene)
    for turbine in ('T1', charts.FARM):
        points = charts.history_for(scene).points(turbine, 'power')
        assert charts.segments(points) == [[(1., 1.), (2., 2.)], [(3., 3.)]]


def test_overflowing_farm_power_keeps_turbine_samples_and_exports_history(telemetry, monkeypatch):
    from wfrl_blender import charts, history

    path, manifest, times, readers, payload = telemetry
    powers = {'T1': 1e308, 'T2': 1e308, 'T3': 0.}
    manifest.update(turbine_ids=list(powers), status='REVIEW_ONLY')
    for tid, value in powers.items():
        readers[tid] = object()
        payload['sources'][tid] = {'sha256': 'source-' + tid}
        payload['turbines'].setdefault(tid, {})['power'] = dict(
            values=[value, value, 1.], unit='MW', source_channel='GenPwr')
    (path / 'telemetry.json').write_text(json.dumps(payload), encoding='utf-8')
    replay = object.__new__(farm_flex.FarmFlex)
    replay.times, replay.manifest, replay.last_telemetry_frame = times, manifest, None
    replay.telemetry = load_fixture(telemetry)
    scene = Scene()
    monkeypatch.setattr(charts, '_scene_histories', {})
    for stamp in (0., 2.):
        replay.record_telemetry(scene, np.zeros((len(powers), 6)), time_s=stamp)

    target = path / 'export.json'
    job = history.ExportJob()
    job.start(target, charts.raw_history_for(scene).snapshot())
    job.thread.join(2)
    assert job.poll() == 'COMPLETE', job.error
    document = json.loads(target.read_text(encoding='utf-8'))
    rows = {s['key'][-2]: s['records'] for s in document['series'] if s['key'][-1] == 'power'}
    invalid, valid = (record['data'] for record in rows[None])
    assert invalid['value'] is None and invalid['validity'] == rows[None][0]['validity_at_export'] == 'invalid'
    assert invalid['error'] and invalid['unit'] == 'MW'
    for item in invalid['provenance']['inputs']:
        tid = item['turbine_id']
        assert item['value'] == rows[tid][0]['data']['value'] == powers[tid]
        assert item['provenance']['source_sha256'] == 'source-' + tid
    assert [item['turbine_id'] for item in invalid['provenance']['inputs']] == list(powers)
    assert valid['validity'] == 'valid' and valid['value'] == 3.
    points = charts.history_for(scene).points(charts.FARM, 'power')
    assert [(p.validity, p.value) for p in points] == [('invalid', None), ('valid', 3.)]
