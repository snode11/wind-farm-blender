"""Same-source UI entry points require a matching optional result payload."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS

import pytest

from wfrl_blender import split_mappo_texture


@pytest.fixture
def ui(monkeypatch):
    bpy = ModuleType('bpy')
    bpy.types = NS(Operator=object)
    props = ModuleType('bpy.props')
    props.IntProperty = props.EnumProperty = lambda **kwargs: kwargs
    handlers = ModuleType('bpy.app.handlers')
    handlers.persistent = lambda function: function
    for name, value in [('bpy', bpy), ('bpy.props', props),
                        ('bpy.app.handlers', handlers), ('blf', ModuleType('blf'))]:
        monkeypatch.setitem(sys.modules, name, value)
    path = Path(split_mappo_texture.__file__).with_name('split_reconstruction_ui.py')
    spec = importlib.util.spec_from_file_location('wfrl_blender._split_ui_contract', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    core = NS(_legacy_available=lambda scene: True, available=lambda scene: True, enabled=lambda scene: True,
              texture_adapter=lambda scene: NS(active=lambda target: False))
    monkeypatch.setattr(module, '_core', lambda: core)
    return NS(module=module, core=core, context=NS(scene={}))


@pytest.mark.parametrize('available', [True, False])
def test_same_source_entry_requires_its_result(ui, monkeypatch, available):
    monkeypatch.setattr(split_mappo_texture, 'available', lambda scene: available)
    assert ui.module.WFRL_OT_SplitReconSameSource.poll(ui.context) is available


def test_missing_result_disables_entry_but_keeps_exit_from_active_texture(ui, monkeypatch):
    monkeypatch.setattr(split_mappo_texture, 'available', lambda scene: False)
    assert not ui.module.WFRL_OT_SplitReconSwitchMode.poll(ui.context)
    ui.core.texture_adapter = lambda scene: NS(active=lambda target: True)
    assert ui.module.WFRL_OT_SplitReconSwitchMode.poll(ui.context)


def test_available_result_does_not_enable_switch_outside_comparison(ui, monkeypatch):
    monkeypatch.setattr(split_mappo_texture, 'available', lambda scene: True)
    ui.core.enabled = lambda scene: False
    assert not ui.module.WFRL_OT_SplitReconSwitchMode.poll(ui.context)


def test_active_texture_needs_geometry_to_switch_back(ui, monkeypatch):
    monkeypatch.setattr(split_mappo_texture, 'available', lambda scene: True)
    ui.core.texture_adapter = lambda scene: NS(active=lambda target: True)
    ui.core._legacy_available = lambda scene: False
    assert not ui.module.WFRL_OT_SplitReconSwitchMode.poll(ui.context)
    assert ui.module.WFRL_OT_SplitReconExit.poll(ui.context)


def test_inspection_only_offers_supported_observation_points(ui):
    point = ui.module.WFRL_OT_SplitReconInspect.__annotations__['point']
    assert point['default'] == 'CURRENT'
    assert [item[0] for item in point['items']] == ['CURRENT', *split_mappo_texture.POINTS]
