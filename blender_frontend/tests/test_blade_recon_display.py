"""Host contracts for saved Blade Recon geometry, inspection, and camera gates."""
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

from blender_frontend.tests.test_blade_recon_data import uniform_sample_data
from blender_frontend.tests.test_cc_reconstruction_lifecycle import Scene, runtime
from wfrl_blender.blade_recon_data import ReconSequence, default_recon_path


def blade_at(vertices):
    obj = MagicMock()
    blocks = obj.data.shape_keys.key_blocks = []

    def add_key(*, name, from_mix):
        assert from_mix is False
        coords = vertices.astype(np.float32).ravel().copy()

        def foreach_set(prop, values):
            assert prop == 'co'
            coords[:] = values

        key = NS(name=name, frame=len(blocks)*10., coords=coords, data=NS(foreach_set=foreach_set))
        blocks.append(key)
        return key

    obj.shape_key_add.side_effect = add_key
    return obj


@pytest.mark.parametrize('frame', [1, 2])
def test_portable_keys_bake_saved_samples_from_either_display_frame(runtime, frame):
    review = runtime.load('blade_recon_review')
    sequence = ReconSequence.from_data(uniform_sample_data())
    geometry = [sequence.geometry(i)[0] for i in range(len(sequence.states))]
    blades = [blade_at(vertices) for vertices in geometry[frame-1]]
    scene = Scene('blade_recon')
    scene.frame_current, scene.frame_set = frame, Mock()
    review.SESSIONS[scene.as_pointer()] = dict(sequence=sequence, blades=blades)
    runtime.bpy.data.images = MagicMock()
    review.bake_portable(scene)
    for b, obj in enumerate(blades):
        keys = obj.data.shape_keys
        assert keys.use_relative is False
        assert [k.name for k in keys.key_blocks] == ['Sample0001', 'Sample0002']
        for i, key in enumerate(keys.key_blocks):
            np.testing.assert_array_equal(key.coords, geometry[i][b].astype(np.float32).ravel())
    scene.frame_set.assert_called_once_with(frame)


def test_review_camera_gate_recovers_both_focal_lengths_and_principal_point(runtime, monkeypatch):
    review = runtime.load('blade_recon_review')
    monkeypatch.setattr(review, 'Matrix', np.array)
    first = ReconSequence(default_recon_path()).cameras[0]
    second = dict(first, name='Other', W=720, H=512, K=[[600, 0, 340], [0, 840, 190], [0, 0, 1]])
    sequence = NS(cameras=[first, second], camera_frames=[], states=[None])
    value = dict(sequence=sequence, cameras=[first, second], pending=False, index=0)
    scene = Scene('blade_recon')
    scene.render, scene.camera = NS(), None
    review.SESSIONS[scene.as_pointer()] = value
    runtime.bpy.data.scenes.append(scene)
    review._RUNNING = True
    review._apply_camera_output(scene, value, 0)
    for camera in sequence.cameras:
        scene.camera = {'blade_recon_camera_name': camera['name']}
        review._tick()
        obj = MagicMock()
        review._apply_camera(obj, camera)
        render, lens = scene.render, obj.data
        width, height = render.resolution_x, render.resolution_y
        assert (width, height) == (camera['W'], camera['H'])
        fx = lens.lens / lens.sensor_width * width
        fy = fx * render.pixel_aspect_x / render.pixel_aspect_y
        cx = (width-1)/2 - lens.shift_x * width
        cy = (height-1)/2 + lens.shift_y * width * fy/fx
        np.testing.assert_allclose([[fx, 0, cx], [0, fy, cy]], camera['K'][:2], rtol=0, atol=1e-12)

    sequence.camera_frames = [[dict(second, W=960)]]
    review._apply_camera_output(scene, value, 0)
    assert scene.render.resolution_x == 960
    original = Scene('comparison')
    original.render = NS(resolution_x=1600, resolution_y=1000, pixel_aspect_x=1., pixel_aspect_y=1.)
    before = vars(original.render).copy()
    review._apply_camera_output(original, dict(sequence=sequence), 0)
    assert vars(original.render) == before


def test_atlas_triangle_preserves_seam_order_and_excludes_degenerate_faces(runtime):
    inspection = runtime.load('blade_recon_inspection')
    rotor = NS(tpl=NS(r=np.array([1., 2.])), cfg=NS(n_ring=4))
    triangles = []
    for start, end in zip(np.arange(4)/4, np.arange(1, 5)/4):
        a, b, c, d = (start, 1.), (end, 1.), (end, 0.), (start, 0.)
        triangles.extend(((a, b, c), (a, c, d)))
    uv = np.array(triangles, dtype=np.float32)
    layer = NS(data=MagicMock())
    layer.data.__len__.return_value = uv.size // 2
    layer.data.foreach_get.side_effect = lambda _, dest: np.copyto(dest, uv.ravel())
    for shift_first, expected in ((False, 1), (True, 6)):
        face, _ = inspection._atlas_triangle(layer, rotor, 1.5, 1.-1e-10, shift_first=shift_first)
        assert face == expected
    uv[0] = uv[0, 0]
    for shift_first in (False, True):
        assert inspection._atlas_triangle(layer, rotor, 1.25, .2, shift_first=shift_first) is None
        face, _ = inspection._atlas_triangle(layer, rotor, 1.25, .4, shift_first=shift_first)
        assert face == 2
