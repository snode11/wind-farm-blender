from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from wfrl_blender import camera_projection as projection, camera_video, nacelle_camera


@pytest.mark.parametrize('requested,expected', [((3840, 2160), (3840, 2470)),
                                               ((2560, 1440), (2560, 1646)),
                                               ((160, 90), (160, 102)),
                                               ((90, 160), (160, 102))])
def test_calibrated_export_uses_natural_even_gate(requested, expected):
    camera = {'wfrl_nacelle_intrinsics': nacelle_camera.INTRINSICS_ID}
    width, height, pixel_x, pixel_y, policy = camera_video.output_geometry(camera, *requested)
    assert (width, height) == expected
    assert height % 2 == 0
    assert width * pixel_x / (height * pixel_y) == pytest.approx(projection.aspect(59, 40))
    assert policy == 'CALIBRATED_GATE_LONG_EDGE_EVEN_SHORT_EDGE'


def test_explicit_noncalibrated_export_rectangle_is_preserved():
    assert camera_video.output_geometry({}, 160, 90) == (160, 90, 1, 1, 'REQUESTED_RECTANGLE')


@pytest.mark.parametrize('target', ['T2', 'T3'])
def test_single_export_releases_t1_bindings_before_removal(frontend_module, monkeypatch, target):
    import wfrl_blender
    from wfrl_blender import farm_flex, split_turbine_context as split, tip_tracking
    editor = frontend_module('wfrl_blender.nrel_defects.editor')
    bpy = frontend_module('bpy')

    class Scene(dict):
        def as_pointer(self):
            return id(self)

    class Objects(dict):
        def __iter__(self):
            return iter(self.values())

    scene = Scene(split_reconstruction_structure_names=['Tower'],
                  split_mappo_texture_structure_names=['Tower'])
    scene.objects = Objects()
    for name in ('WFRL.Turbine.T1.Tower', f'WFRL.Turbine.{target}.YawRoot',
                 'SplitRecon.Reference.Tower', 'SplitTexture.B1', 'SplitMappoTexture.B1'):
        scene.objects[name] = NS(name=name, type='MESH')
    scene.render, scene.cycles = NS(image_settings=NS()), NS()
    camera = NS(name='Video', type='CAMERA', parent=scene.objects[f'WFRL.Turbine.{target}.YawRoot'],
                data=NS(type='PERSP', animation_data=None, dof=NS(focus_object=None)),
                get={'wfrl_nacelle_camera': True}.get, constraints=[], animation_data=None)
    scene.objects[camera.name] = camera
    active = NS(readers=dict.fromkeys(['T1', 'T2', 'T3']), blades=[], towers=[], fittings=[], cache={})
    monkeypatch.setattr(wfrl_blender, 'register', Mock())
    monkeypatch.setattr(farm_flex, 'attach', Mock())
    monkeypatch.setattr(farm_flex, 'active_for', lambda owner: active)
    monkeypatch.setattr(tip_tracking, 'discard', Mock())
    monkeypatch.setattr(split, '_SESSIONS', {id(scene): {'group': object()}})
    monkeypatch.setattr(editor, 'detach', Mock())
    bpy.app.background, bpy.context.scene = True, scene

    def remove(obj, *, do_unlink):
        if obj.name == 'WFRL.Turbine.T1.Tower':
            editor.detach.assert_called_once_with(scene, restore=False)
            assert id(scene) not in split._SESSIONS
            assert 'split_reconstruction_structure_names' not in scene
            assert 'split_mappo_texture_structure_names' not in scene
        del scene.objects[obj.name]

    bpy.data.objects.remove.side_effect = remove
    args = NS(scene='farm.blend', package='farm', turbine=target, camera='Video', scene_scope='single',
              engine='cycles', device='cpu', samples=1, width=160, height=90, fps=20,
              exr_codec='ZIP', focus_distance=None, aperture=None)
    camera_video.prepare_scene(args)
    split.sync(scene)
    assert set(scene.objects.keys()) == {'Video', f'WFRL.Turbine.{target}.YawRoot'}
