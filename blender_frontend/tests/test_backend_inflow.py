import math
from types import SimpleNamespace
import pytest
import numpy as np
from wfrl_blender import backend_inflow as flow


@pytest.mark.parametrize('hub_speed', [None, [6.5]])
def test_bts_snapshot_keeps_configured_speed_out_of_effective_inflow(hub_speed):
    from wfrl.blender_bridge.messages import FrameDecoder, encode_message
    from wfrl.blender_bridge.snapshot_adapter import SnapshotAdapter
    from wfrl.scene.schema import Scene, Turbine
    from wfrl_blender.live_scene import snapshot_scene

    source = Scene(wind_speed=8., turbulence='sample.bts', turbines=[Turbine('T1', 0., 0.)])
    measure = {'wind_conditions': {'statistics': {
        'farm_inflow': {'status': 'unavailable'}, 'loaded_bts': {'mean_streamwise_speed_mps': 10.}}}}
    if hub_speed is not None:
        measure['wind_speed'] = hub_speed
    sample = SimpleNamespace(step=1, measure=measure, ctx={}, farm_power=None, reward=0.)
    encoded = SnapshotAdapter(source, 'bts').encode(sample)
    wire = encode_message(dict(protocol_version=1, type='snapshot', session_id='bts', sequence=1,
                               payload=encoded))
    data = FrameDecoder().feed(wire)[0]['payload']
    scene = {'wfrl_scene_kind': 'live', 'wfrl_cinematic_inflow_valid': True,
             'wfrl_wind_speed_mps': 9., flow.KEY: '[[0,9,0,0]]'}
    assert not flow.record(scene, data)
    assert not flow.active(scene) and not flow.history(scene)
    assert 'wfrl_wind_speed_mps' not in scene
    inflow = data['scene']['inflow']
    assert 'speed' not in inflow and inflow['configured_speed'] == source.wind_speed
    assert inflow['speed_role'] == 'overridden_by_bts'
    assert snapshot_scene(data).wind_speed_mps == source.wind_speed
    wind = data['farm']['wind_speed']
    assert wind['value'] is None and wind['validity'] == 'unsupported'
    if hub_speed is not None:
        assert data['turbines'][0]['channels']['wind_speed']['value'] == hub_speed[0]


def test_legacy_bts_snapshot_requires_a_valid_farm_wind_channel():
    data = payload()
    data['scene'].update(backend='fastfarm')
    data['scene']['inflow']['turbulence'] = 'sample.bts'
    scene = {}
    assert not flow.record(scene, data)
    wind = dict(value=5.5, validity='valid', fidelity='DIRECT', unit='m/s', error=None,
                provenance={'backend_session': 's', 'channel': 'farm_inflow'},
                source_age_seconds=0., stale_after_seconds=2.)
    data['farm'] = {'wind_speed': wind}
    assert flow.record(scene, data) and scene['wfrl_wind_speed_mps'] == 5.5
    for changes in ({'validity': 'stale'}, {'source_age_seconds': 2.}, {'fidelity': 'SYNTH'},
                    {'unit': 'mph'}, {'value': True}):
        data['farm']['wind_speed'] = dict(wind, **changes)
        assert not flow.record(scene, data)
        assert not scene['wfrl_cinematic_inflow_valid']

def payload(t=1,speed=8,direction=270):
    return {'timestamp':{'value':t},'scene':{'inflow':{'speed':speed,'direction':direction}}}

def test_history_reset_invalid_and_heading_convention():
    scene={'wfrl_scene_kind':'live'}
    assert flow.record(scene,payload())
    assert flow.active(scene)
    flow.record(scene,payload(2,10,0))
    rows=flow.history(scene)
    assert flow.sample(rows,1.5)==(8,0)
    assert math.isclose(flow.sample(rows,2)[1],1.5*math.pi)
    flow.record(scene,payload(.5,0,90))
    assert len(flow.history(scene))==1
    assert flow.sample(flow.history(scene),.5)[0]==0
    assert not flow.record(scene,payload(3,float('nan')))
    assert not flow.active(scene)
    scene['wfrl_scene_kind']='demo'
    flow.record(scene,payload())
    assert not flow.active(scene)

def test_duplicate_and_bounded_history():
    scene={}
    flow.record(scene,payload())
    flow.record(scene,payload(speed=12))
    assert len(flow.history(scene))==1
    assert flow.history(scene)[0][1]==12
    for i in range(2050):flow.record(scene,payload(i))
    assert len(flow.history(scene))==2048


@pytest.mark.parametrize('at', [-10., 0., .25, .5, 12.25, 700., 1023.5, 2000.])
def test_held_samples_match_saved_history_at_boundaries(at):
    rows = [[i * .5, 8. + (i % 13) * .1, (i % 17) * .02, i * 4.] for i in range(2048)]
    expected = next((row for row in reversed(rows) if row[0] <= at), rows[0])
    assert flow.sample(rows, at) == (expected[1], expected[2])


def test_wind_transport_preserves_integrals_and_observes_updated_history():
    from bisect import bisect_right
    from wfrl_blender.cinematic import WindTransport
    rows = [[i * .5, 8. + (i % 13) * .1, (i % 17) * .02, i * 4.] for i in range(2048)]

    def reference(at):
        row = rows[max(0, bisect_right([row[0] for row in rows], at) - 1)]
        return row[1], row[2]

    for speed in (8., 1.):
        expected = WindTransport(1000., speed, lambda at: reference(at)[1], lambda at: reference(at)[0])
        actual = WindTransport(1000., speed, lambda at: flow.sample(rows, at)[1], lambda at: flow.sample(rows, at)[0])
        for field in ('times', 'angles', 'distance', 'integral', 'current'):
            np.testing.assert_array_equal(getattr(actual, field), getattr(expected, field))
        assert actual.current_distance == expected.current_distance
    rows[2000][1:] = [11., -.4, 9000.]
    assert flow.sample(rows, 1000.) == (11., -.4)
