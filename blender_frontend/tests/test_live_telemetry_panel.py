"""Live telemetry cards use the backend's owning scene without clearing its data."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import pytest

from wfrl_blender import charts, farm_flex, runtime
from wfrl_blender.animation import KinematicState
from wfrl_blender.state import FrontendState
from test_animation_math import snapshot


class Scene(dict):
    def as_pointer(self):
        return id(self)


class Layout:
    def __init__(self):
        self.labels = []

    def label(self, **kwargs):
        self.labels.append(kwargs.get('text', ''))

    def row(self, **kwargs):
        return self

    def box(self, **kwargs):
        return self

    def operator(self, *args, **kwargs):
        return NS()


@pytest.fixture
def live_cards(monkeypatch):
    owner, other = Scene(name='owner'), Scene(name='other')
    bpy = NS(types=NS(Panel=object, Operator=object), props=NS(EnumProperty=lambda **kw: kw),
             data=NS(scenes=[owner, other]), context=NS(scene=owner))
    monkeypatch.setitem(sys.modules, 'bpy', bpy)
    monkeypatch.setitem(sys.modules, 'wfrl_blender.panels.diagnostics', NS(draw_diagnostic=lambda *args, **kwargs: None))
    module_path = Path(runtime.__file__).parent / 'panels/telemetry.py'
    spec = importlib.util.spec_from_file_location('wfrl_blender.panels._telemetry_contract', module_path)
    panel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(panel)
    kinematics = KinematicState()
    kinematics.apply_snapshot(snapshot())
    monkeypatch.setattr(runtime, 'kinematics', kinematics)
    monkeypatch.setattr(runtime, '_backend_scene', owner)
    monkeypatch.setattr(runtime, '_state', FrontendState(connection='CONNECTED', confirmed=True, session_id='s'))
    monkeypatch.setattr(runtime, 'safety_events', [dict(payload=dict(message='owner event'))])
    monkeypatch.setattr(charts, 'export_job', NS(poll=lambda: 'IDLE'))
    monkeypatch.setattr(farm_flex, 'is_active', lambda scene: False)
    return NS(panel=panel.WFRL_PT_live_telemetry, owner=owner, other=other, bpy=bpy)


def labels_for(live_cards, scene):
    live_cards.bpy.context.scene = scene
    layout = Layout()
    assert live_cards.panel.poll(live_cards.bpy.context)
    live_cards.panel.draw(NS(layout=layout), live_cards.bpy.context)
    return layout.labels


def test_other_scene_cards_do_not_show_backend_values_or_events(live_cards):
    before = labels_for(live_cards, live_cards.owner)
    assert 'Step 99 / interactive_training' in before
    assert 'Safety events retained: 1' in before

    other = labels_for(live_cards, live_cards.other)
    assert not any(text.startswith(('Step ', 'Yaw:', 'RPM:')) for text in other)
    assert 'WAITING / no backend snapshot' in other
    assert 'Safety events retained: 0' in other

    assert labels_for(live_cards, live_cards.owner) == before
    assert runtime.kinematics.snapshot['step'] == 99


def test_removed_owner_cards_keep_snapshot_hidden(live_cards):
    live_cards.bpy.data.scenes.remove(live_cards.owner)
    labels = labels_for(live_cards, live_cards.other)
    assert 'WAITING / no backend snapshot' in labels
    assert not any(text.startswith('Step ') for text in labels)


def test_safety_history_follows_telemetry_scene_ownership(frontend_module, live_cards, monkeypatch):
    from wfrl_blender.protocol import validate_message
    from test_animation_math import record

    panel = frontend_module('wfrl_blender.panels.safety').WFRL_PT_WorkflowSafety
    event = dict(protocol_version=1, type='safety_event', session_id='s', sequence=1,
                 payload=dict(event_id='owner-warning', severity='warning', message='Owner only', turbine_id='T1',
                              mode='demo', step=1, timestamp=dict(value=1., timebase='simulation_seconds'),
                              data=record({'rule': 'yaw_limit'}, '', stale_after_seconds=10)))
    validate_message(event)
    monkeypatch.setattr(runtime, 'backend_events', [])
    monkeypatch.setattr(runtime, 'safety_events', [])
    runtime._apply_messages([event])

    def safety_labels(scene):
        live_cards.bpy.context.scene = scene
        layout = Layout()
        panel.draw(NS(layout=layout), live_cards.bpy.context)
        return layout.labels

    owner, other = live_cards.owner, live_cards.other
    before = safety_labels(owner)
    assert 'Retained events: 1 / 256' in before and 'Owner only' in before and 'yaw_limit: 1' in before
    assert 'Safety events retained: 0' in labels_for(live_cards, other)
    assert safety_labels(other) == ['No backend safety events for this scene']
    assert safety_labels(owner) == before
    live_cards.bpy.data.scenes.remove(owner)
    assert safety_labels(other) == ['No backend safety events for this scene']
    assert runtime.safety_events == [event]


def test_selected_native_group_precedes_core_cards_and_hides_other_groups(live_cards):
    owner = live_cards.owner
    owner.wfrl_chart_channel = 'tip_dx'
    records = runtime.kinematics.snapshot['turbines'][0]['channels']
    source = next(iter(records.values()))
    records['power'] = dict(source, value=1., unit='MW')
    for key in charts.SOLVER_OUTPUT_CHANNELS:
        records[key] = dict(source, value=1., unit=charts.SOLVER_OUTPUT_CHANNELS[key]['unit'],
                            timestamp=dict(value=12.5, timebase='simulation_seconds'))
    labels = labels_for(live_cards, owner)
    selected = [text for text in labels if 'Tip displacement x:' in text]
    assert len(selected) == 3
    assert not any('Tip displacement y:' in text for text in labels)
    assert labels.index(selected[0]) < next(i for i,text in enumerate(labels) if text.startswith('Power:'))
    assert 'Sample: 12.5 s' in labels


@pytest.mark.parametrize('value', [1, 'warning', [1], True, None, {}, {'rule': ['limit']},
                                   {'rule': {'id': 1}}, {'rule': 3}])
def test_safety_history_draws_protocol_values_without_rule_details(frontend_module, live_cards, monkeypatch, value):
    from wfrl_blender.protocol import validate_message
    from test_animation_math import record

    panel = frontend_module('wfrl_blender.panels.safety').WFRL_PT_WorkflowSafety
    monkeypatch.setattr(runtime, 'backend_events', [])
    monkeypatch.setattr(runtime, 'safety_events', [])
    details = {'rule': 'yaw_limit', 'control': 'yaw', 'requested': 8, 'applied': 6}
    for sequence, (raw, scope) in enumerate(((details, 'T1'), (value, None)), 1):
        data = record(raw, '', stale_after_seconds=10)
        if raw is None:
            data.update(validity='waiting', error='Waiting for details')
        event = dict(protocol_version=1, type='safety_event', session_id='s', sequence=sequence,
                     payload=dict(event_id=str(sequence), severity='warning', message=f'Event {sequence}',
                                  turbine_id=scope, mode='demo', step=sequence, data=data,
                                  timestamp=dict(value=sequence, timebase='simulation_seconds')))
        validate_message(event)
        runtime._apply_messages([event])
    layout = Layout()
    panel.draw(NS(layout=layout), live_cards.bpy.context)
    assert {'Event 1', 'Event 2', 'Step 2 / farm / warning', 'yaw_limit: 1', 'unknown: 1',
            'yaw: requested 8 / applied 6'} <= set(layout.labels)
