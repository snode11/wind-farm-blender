"""Backend workbench controls and scene configuration on a host-side layout."""
from types import SimpleNamespace as NS

import pytest

from wfrl_blender import home_state, runtime
from wfrl_blender.state import FrontendState


class Scene(dict):
    pass


class Layout:
    def __init__(self, parent=None):
        self.parent = parent
        self.enabled = True
        self.buttons = {} if parent is None else parent.buttons
        self.labels = [] if parent is None else parent.labels

    @property
    def active(self):
        return self.enabled and (self.parent is None or self.parent.active)

    def column(self, **kwargs): return Layout(self)
    row = column
    def panel(self, *args, **kwargs): return self.column(), None
    def prop(self, *args, **kwargs): pass
    def label(self, *, text, **kwargs): self.labels.append(text)

    def operator(self, identifier, *, text='', **kwargs):
        self.buttons[text or identifier] = self.active
        return NS()


@pytest.fixture
def workbench(frontend_module, monkeypatch):
    scene = Scene(wfrl_scene_kind='live')
    scene.wfrl_workflow = NS(override_scene=False)
    context = NS(scene=scene, window_manager=NS(wfrl_home_page='BACKEND'))
    home = frontend_module('wfrl_blender.panels.home')
    monkeypatch.setattr(home.bpy, 'context', context)
    monkeypatch.setattr(runtime, '_state', FrontendState(connection='CONNECTED'))
    monkeypatch.setattr(runtime, '_client', None)
    monkeypatch.setattr(runtime, '_pending_command', None)
    monkeypatch.setattr(runtime, '_desired_mode', 'demo')
    monkeypatch.setattr(runtime, 'workflow_scene', {})
    tasks = []
    monkeypatch.setattr(home_state, 'foreground_tasks', lambda scene: tasks)
    monkeypatch.setattr(home, 'draw_status', lambda layout, ctx: home.busy_reason(ctx.scene))
    return NS(home=home, context=context, tasks=tasks)


def test_capture_locks_home_backend_scene_and_run_controls(workbench):
    for capturing in (False, True, False):
        workbench.tasks[:] = [home_state.TaskStatus('capture', True, True, 'CAPTURING')] if capturing else []
        layout = Layout()
        workbench.home.WFRL_PT_Home.draw(NS(layout=layout), workbench.context)
        assert layout.buttons['wfrl.bridge_disconnect'] is not capturing
        assert layout.buttons['wfrl.load_configured_scene'] is not capturing
        assert layout.buttons['Start Backend Demo'] is not capturing


def test_capture_blocks_scene_replacement_polls(workbench, frontend_module):
    load = frontend_module('wfrl_blender.operators.workflow').WFRL_OT_LoadConfiguredScene
    mode = frontend_module('wfrl_blender.operators.connection').WFRL_OT_Mode
    assert load.poll(workbench.context) and mode.poll(workbench.context)
    workbench.tasks.append(home_state.TaskStatus('capture', True, True, 'CAPTURING'))
    assert (load.poll(workbench.context), mode.poll(workbench.context)) == (False, False)
    workbench.tasks.clear()
    assert load.poll(workbench.context) and mode.poll(workbench.context)
    runtime.get_state().connection = 'DISCONNECTED'
    assert not load.poll(workbench.context)


def test_capture_blocks_alternate_backend_start_and_preserves_stop(workbench, frontend_module, monkeypatch):
    workflow = frontend_module('wfrl_blender.operators.workflow')
    panel = frontend_module('wfrl_blender.panels.run').WFRL_PT_WorkflowRun
    operator = frontend_module('wfrl_blender.operators.run').WFRL_OT_BackendRun()
    workbench.tasks.append(home_state.TaskStatus('capture', True, True, 'CAPTURING'))
    sent, reports = [], []
    monkeypatch.setattr(workflow, 'launch_options', lambda *args: {})
    monkeypatch.setattr(runtime, 'send_command', lambda action, args: sent.append(action))
    operator.report = lambda level, reason: reports.append(reason)
    layout = Layout()
    panel.draw(NS(layout=layout), workbench.context)
    operator.action = 'start'
    result = operator.execute(workbench.context)
    assert (layout.buttons['Start Backend Demo'], result, sent) == (False, {'CANCELLED'}, [])
    assert any('相机采集' in reason for reason in reports)
    runtime.get_state().run_status = 'RUNNING'
    panel.draw(NS(layout=layout), workbench.context)
    assert layout.buttons['Stop']
    operator.action = 'stop'
    assert operator.execute(workbench.context) == {'FINISHED'} and sent == ['stop']


@pytest.mark.parametrize('backend,live', [
    ('fastfarm', None), ('fastfarm', False), ('fastfarm', True), ('floris', None)])
def test_direction_hint_matches_configured_inflow(workbench, frontend_module, backend, live):
    panel = frontend_module('wfrl_blender.panels.scene').WFRL_PT_WorkflowScene
    inflow = {'speed': 8, 'direction': 225}
    if live is not None:
        inflow['live_direction'] = live
    runtime.workflow_scene.update(backend=backend, inflow=inflow)
    layout = Layout()
    panel.draw(NS(layout=layout), workbench.context)
    assert 'Requested: 8 m/s @ 225 deg' in layout.labels
    assert 'Actual inflow: inspect live telemetry' in layout.labels
    assert 'FAST.Farm ignores requested direction' not in layout.labels
    assert ('Case generation aligns the layout to this direction' in layout.labels) == (
        backend == 'fastfarm' and not live)
    assert ('Live analytic wind starts from this direction' in layout.labels) == (live is True)
