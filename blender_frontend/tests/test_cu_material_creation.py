"""Failed palette construction cannot publish an incomplete new material."""
import sys
from types import SimpleNamespace as NS

import pytest

from wfrl_blender import materials


class Material(dict):
    users = 0
    use_fake_user = False
    library = None

    def __bool__(self):
        return True

    def __init__(self, name):
        self.name = name
        self.node_tree = NS(nodes=self, links=NS())

    def __iter__(self):
        raise RuntimeError('node construction failed')

    def clear(self):
        raise RuntimeError('node construction failed')

    def get(self, name, default=None):
        raise RuntimeError('node construction failed')


@pytest.fixture
def material_store(monkeypatch, stub_module):
    class Store(dict):
        def new(self, name):
            value = Material(name)
            self[name] = value
            return value

        def remove(self, value):
            del self[value.name]

    store = Store()
    monkeypatch.setitem(sys.modules, 'bpy', NS(data=NS(materials=store)))

    def terrain_shader(_):
        raise RuntimeError('node construction failed')

    stub_module('wfrl_blender.landscape', terrain_shader=terrain_shader)
    return store


@pytest.mark.parametrize('kind', ['tower', 'wake_line', 'terrain', 'volume', 'tip'])
def test_failed_new_material_initialization_releases_the_datablock(material_store, kind):
    with pytest.raises(RuntimeError, match='construction failed'):
        if kind == 'volume':
            materials.wake_volume_material()
        elif kind == 'tip':
            materials.ensure_blade_tip_markings([])
        else:
            materials.get_material(kind)
    assert material_store == {}


def test_failed_existing_material_initialization_never_deletes_user_data(material_store):
    existing = material_store.new('WFRL.tower')
    with pytest.raises(RuntimeError, match='construction failed'):
        materials.get_material('tower')
    assert material_store['WFRL.tower'] is existing


@pytest.mark.parametrize('name', ['原理化 BSDF', 'Principled BSDF', 'Paint.001'])
def test_tip_paint_uses_shader_type(material_store, name):
    class Nodes(list):
        def get(self, key):
            return next((node for node in self if node.name == key), None)

    mat = material_store.new('Tip')
    sockets = {key: NS(default_value=None) for key in
               ('Base Color', 'Roughness', 'Emission Color', 'Emission Strength')}
    mat.node_tree.nodes = Nodes([NS(type='OUTPUT_MATERIAL', name='输出'),
                                 NS(type='BSDF_PRINCIPLED', name=name, inputs=sockets)])
    materials._configure_tip_material(mat)
    assert sockets['Base Color'].default_value == (.8, .006, .012, 1)
    assert sockets['Emission Strength'].default_value == .7


@pytest.mark.parametrize('name', ['自发光', 'Emission', 'Label.001'])
def test_existing_down_label_uses_emission_type(frontend_module, stub_module, name):
    stub_module('wfrl_blender.manual_control')
    cameras = frontend_module('wfrl_blender.manual_down_cameras')
    color = NS(default_value=None)
    mat = Material('T1.Label.B1')
    mat.node_tree.nodes = [NS(type='OUTPUT_MATERIAL', name='输出'),
                           NS(type='EMISSION', name=name, inputs={'Color': color})]
    cameras.bpy.data.materials.get.return_value = mat
    assert cameras._label_material({'wfrl_manual_owner': 'T1'}, 'B1', (.25, .5, 1.)) is mat
    assert color.default_value == (.25, .5, 1., 1.)
    cameras.bpy.data.materials.new.assert_not_called()
