from types import SimpleNamespace
import pytest
from wfrl.blender_bridge.backend_session import BackendSession
from wfrl.blender_bridge.workflow import configured_scene, validate_run_options
from wfrl.scene.schema import load_scene


@pytest.mark.parametrize('field', ['dt', 'x', 'y'])
@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf')])
def test_scene_loader_rejects_nonfinite_clock_and_coordinates(tmp_path, field, value):
    import yaml
    source = load_scene('scenes/turb3_demo.yaml')
    data = source.to_dict()
    if field == 'dt':
        data['dt'] = value
    else:
        data['layout'][0][field] = value
    path = tmp_path / 'nonfinite.yaml'
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError):
        load_scene(str(path))


def test_scene_load_rejects_unserializable_payload_without_mutating_the_session(tmp_path):
    import yaml
    source = load_scene('scenes/turb3_demo.yaml')
    data = source.to_dict()
    data['sensors'] = [dict(type='power', params={'unused': float('nan')})]
    path = tmp_path / 'nonfinite-sensor-parameter.yaml'
    path.write_text(yaml.safe_dump(data))
    session = BackendSession(source)
    session._channel_states = {'power': True}
    observation = ('snapshot', {'untouched': True})
    session._latest = observation
    with pytest.raises(ValueError):
        session.command({'command': 'scene.load', 'arguments': {'scene': str(path)}})
    assert session.scene is source
    assert session.state_revision == 0
    assert session._channel_states == {'power': True}
    assert session._latest is observation
    assert len(session._events) == 0


def test_overrides_validate_without_mutating_source():
    source = load_scene('scenes/turb3_demo.yaml')
    changed = configured_scene(source, {'inflow': {'speed': 12}, 'terrain': 'gobi'})
    assert source.wind_speed == 8
    assert changed.wind_speed == 12 and changed.terrain == 'gobi'
    with pytest.raises(ValueError): configured_scene(source, {'inflow': {'speed': 90}})
    with pytest.raises(ValueError): configured_scene(source, {'layout': []})


def test_bridge_scene_load_passes_live_wind_to_the_case():
    source = load_scene('scenes/turb3_demo.yaml')
    session = BackendSession(source)
    session.command({'command': 'scene.load', 'arguments': {'scene': source.source_path,
                     'scene_overrides': {'inflow': {'live_direction': True, 'direction': 320}}}})
    assert session.scene.make_case().dict()['live_wind_bearing'] == 320
    assert any('VTK' in note for note in session.scene.notes)
    assert not source.live_direction
    fixed = configured_scene(session.scene, {'inflow': {'live_direction': False}})
    assert not fixed.live_direction and any('回合内保持' in note for note in fixed.notes)


@pytest.mark.parametrize('overrides', [
    {'inflow': {'live_direction': 'true'}},
    {'inflow': {'live_direction': True, 'turbulence': 'box.bts'}},
    {'backend': 'floris', 'inflow': {'live_direction': True}},
    {'physics': {'tower_flex': True},
     'substructure': {'model': 'oc3_monopile', 'hs_m': 2., 'tp_s': 8., 'direction_deg': 0., 'seed': 31},
     'inflow': {'live_direction': True}},
    {'inflow': {'unknown_field': True}},
])
def test_bridge_rejects_incompatible_inflow_without_changing_source(overrides):
    source = load_scene('scenes/turb3_demo.yaml')
    with pytest.raises(ValueError):
        configured_scene(source, overrides)
    assert not source.live_direction


def test_replay_requires_existing_checkpoint_before_worker_creation(tmp_path):
    with pytest.raises(ValueError, match='ckpt_path'): validate_run_options('replay', {})
    with pytest.raises(ValueError, match='does not exist'):
        validate_run_options('replay', {'ckpt_path': str(tmp_path / 'missing')})
    with pytest.raises(ValueError, match='positive integer'):
        validate_run_options('interactive_training', {'n_steps': 0})


@pytest.mark.parametrize('n_epochs', [0, -1, True, 1.0, '1', None])
def test_run_options_require_positive_integer_n_epochs(n_epochs):
    with pytest.raises(ValueError, match='n_epochs.*positive integer'):
        validate_run_options('interactive_training', {'n_epochs': n_epochs})


@pytest.mark.parametrize('command', ['scene.load', 'run.reset'])
def test_reset_detaches_channels_only_after_cleanup(command):
    source = load_scene('scenes/turb3_demo.yaml')
    session = BackendSession(source)
    trainer = SimpleNamespace(error=None, running=False, pending_cleanup_resources=['driver'],
                              topics=lambda: ['old'], set_enabled=lambda topic, enabled: None,
                              channel_table=lambda: [('old', 'sensor', 'DIRECT', True, 'fixture')])
    trainer.runtime = trainer
    session._trainer = trainer
    session.lifecycle('STOPPED')
    request = {'command': command, 'arguments': {'scene': source.source_path} if command == 'scene.load' else {}}
    with pytest.raises(ValueError, match='cleanup'):
        session.command(request)
    assert session._trainer is trainer and not session.cleanup_confirmed
    trainer.pending_cleanup_resources.clear()
    subscription = {'command': 'channel.set', 'arguments': {'topic': 'old', 'enabled': False}}
    session.command(subscription)
    assert session.synchronization_state()['channel_table'][0][0] == 'old'
    session.command(request)
    state = session.synchronization_state()
    assert state['run_status'] == 'READY' and state['cleanup_confirmed']
    assert state['channel_table'] == [] and state['channel_states'] == {}
    assert session._trainer is None
    with pytest.raises(ValueError, match='topic'):
        session.command(subscription)


def test_scene_load_errors_are_atomic_and_active_session_locked():
    source = load_scene('scenes/turb3_demo.yaml')
    session = BackendSession(scene=source)
    with pytest.raises(ValueError):
        session.command({'command': 'scene.load', 'arguments': {'scene': source.source_path,
            'scene_overrides': {'inflow': {'speed': 100}}}})
    assert session.scene is source
    session.status = 'RUNNING'
    with pytest.raises(ValueError, match='active'):
        session.command({'command': 'scene.load', 'arguments': {'scene': source.source_path}})


def test_channel_subscriptions_require_real_topic_and_boolean():
    session = BackendSession()
    request = {'command': 'channel.set', 'arguments': {'topic': 'lidar', 'enabled': False}}
    with pytest.raises(ValueError): session.command(request)
    session._trainer = SimpleNamespace(error=None, running=False, runtime=SimpleNamespace(
        topics=lambda: ['lidar'], channel_table=lambda: [], set_enabled=lambda topic, enabled: None))
    session.command(request)
    assert session._channel_states == {'lidar': False}
    request['arguments']['enabled'] = 'false'
    with pytest.raises(ValueError): session.command(request)


def test_channel_table_uses_protocol_fidelity_names():
    session = BackendSession()
    session._trainer = SimpleNamespace(running=False, error=None, runtime=SimpleNamespace(channel_table=lambda: [
        ('direct', 'DirectSensor', '直读', True, 'simulator'),
        ('derived', 'DerivedSensor', '导出', True, 'formula'),
        ('synth', 'SynthSensor', '合成', False, 'fixture'),
        ('canonical', 'CanonicalSensor', 'DIRECT', True, 'simulator'),
    ]))
    assert session.channel_table() == [
        ['direct', 'DirectSensor', 'DIRECT', True, 'simulator'],
        ['derived', 'DerivedSensor', 'EXPORTED', True, 'formula'],
        ['synth', 'SynthSensor', 'SYNTH', False, 'fixture'],
        ['canonical', 'CanonicalSensor', 'DIRECT', True, 'simulator'],
    ]
def test_pitch_command_and_measured_are_distinct():
    from wfrl.blender_bridge.snapshot_adapter import SnapshotAdapter
    source = load_scene('scenes/turb3_ctrl3.yaml')
    snap = SimpleNamespace(step=1, ctx={}, measure={'pitch': [3, 4, 5],
        'pitch_meas': [1, 2, 3]}, farm_power=0, reward=0)
    channels = SnapshotAdapter(source, 'test').encode(snap)['turbines'][0]['channels']
    assert channels['pitch_command']['value'] == 3
    assert channels['pitch_measured']['value'] == channels['pitch']['value'] == 1


def test_rotor_fidelity_follows_actual_source_and_missing_reward_is_explicit():
    from types import SimpleNamespace
    from wfrl.blender_bridge.snapshot_adapter import SnapshotAdapter
    source = SimpleNamespace(turbines=[SimpleNamespace(id='T1')], backend='floris', dt=1., controls=[])
    snap = SimpleNamespace(step=1, iters_done=2, phase='sampling', ctx={},
                           measure={'rotor_speed': [8.]}, farm_power=1., reward=.2)
    payload = SnapshotAdapter(source, 's').encode(snap)
    channels = payload['turbines'][0]['channels']
    assert channels['rotor_speed']['fidelity'] == 'DIRECT'
    assert channels['reward']['validity'] == 'unsupported'
    assert channels['reward']['value'] is None
    source.backend = 'fastfarm'
    channels = SnapshotAdapter(source, 's').encode(snap)['turbines'][0]['channels']
    assert channels['rotor_speed']['fidelity'] == 'DIRECT'
    assert channels['rotor_speed']['validity'] == 'unsupported'
    assert channels['rotor_speed']['value'] is None
    snap.ctx['channel_sources'] = {'rotor_speed': {'fidelity': 'EXPORTED',
        'provenance': {'file': 'actual-turbine.out', 'channel': 'RotSpeed'}}}
    channels = SnapshotAdapter(source, 's').encode(snap)['turbines'][0]['channels']
    assert channels['rotor_speed']['fidelity'] == 'EXPORTED'
    assert channels['rotor_speed']['provenance']['channel'] == 'RotSpeed'
    assert payload['iteration'] == 2 and payload['phase'] == 'sampling'
