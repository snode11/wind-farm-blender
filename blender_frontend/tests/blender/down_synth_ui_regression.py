"""Down synth background operators, scene ownership and EEVEE output-frame sampling."""
from collections import defaultdict
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np


def test_background_uv_transform():
    from wfrl_blender.down_synth.textures import background_uv_transform

    identity = ((1, 1, 1), (0, 0, 0))
    assert background_uv_transform(2, (160, 40), 'COVER') == ((.5, 1, 1), (.25, 0, 0))
    assert background_uv_transform(2, (40, 80), 'COVER') == ((1, .25, 1), (0, .375, 0))
    assert background_uv_transform(2, (80, 40), 'COVER') == identity
    assert background_uv_transform(2, (40, 80), 'STRETCH') == identity


def _image(synth, scene, part='Ground'):
    return synth.obj(scene, part).active_material.node_tree.nodes['Image'].image


def _entry_preserves_legacy(synth, ui, old, origin):
    import bpy

    window = bpy.context.window
    old.name = 'A legacy Down'
    old[synth.VERSION_KEY] = 4
    with synth.quiet():
        old.wfrl_synth.camera_label = '旧相机自定义标签'
        old.wfrl_synth.backgrounds.clear()
    snapshot = ui.recorder.snapshot_of(old.wfrl_synth)
    ui.recorder._store(old, [dict(snapshot, camera_label='第一条'), snapshot])
    saved = (synth.settings_dict(old.wfrl_synth), old[ui.recorder.SNAPSHOTS_KEY], old[synth.PLAN_KEY])

    def check_old():
        assert bpy.data.scenes.get('A legacy Down') == old and old[synth.VERSION_KEY] == 4
        assert (synth.settings_dict(old.wfrl_synth), old[ui.recorder.SNAPSHOTS_KEY], old[synth.PLAN_KEY]) == saved

    assert bpy.ops.wfrl.down_synth_leave() == {'FINISHED'} and window.scene == origin
    assert bpy.ops.wfrl.down_synth_enter() == {'FINISHED'} and window.scene == old
    check_old()
    layout = Mock()
    ui.WFRL_PT_DownSynth.draw(SimpleNamespace(layout=layout), bpy.context)
    layout.label.assert_called_with(text=synth.validate(old)[1], icon='ERROR')
    layout.operator.assert_called_with('wfrl.down_synth_enter', text='重新创建场景', icon='FILE_REFRESH')
    assert layout.operator.return_value.recreate is True

    first, last = synth.build_scene(), synth.build_scene()
    first.name, last.name = 'B valid Down', 'C valid Down'
    assert bpy.ops.wfrl.down_synth_leave() == {'FINISHED'}
    assert bpy.ops.wfrl.down_synth_enter() == {'FINISHED'} and window.scene == first
    window.scene = last
    assert bpy.ops.wfrl.down_synth_enter() == {'FINISHED'}
    last.name = 'Z renamed Down'
    assert bpy.ops.wfrl.down_synth_leave() == {'FINISHED'}
    assert bpy.ops.wfrl.down_synth_enter() == {'FINISHED'} and window.scene == last
    check_old()
    window.scene = old
    synth.remove_scene(first)
    synth.remove_scene(last)


def _recreate(synth, ui):
    import bpy

    window = bpy.context.window
    origin = window.scene
    assert bpy.ops.wfrl.down_synth_enter() == {'FINISHED'}
    old = window.scene
    old_uid = old.session_uid
    blade = synth.obj(old, 'Blade')
    origin.collection.objects.link(blade)
    old.collection.objects.unlink(blade)
    valid, reason = synth.validate(old)
    assert not valid and 'Blade' in reason
    old.collection.objects.link(blade)
    origin.collection.objects.unlink(blade)
    assert synth.validate(old)[0]
    _entry_preserves_legacy(synth, ui, old, origin)
    blade_name, mesh_name = blade.name, blade.data.name
    shadow_name = synth.obj(old, 'Shadow').name
    shared = synth.obj(old, 'Tower')
    origin.collection.objects.link(shared)
    look_node = next(node for node in shared.active_material.node_tree.nodes if node.type == 'GROUP')
    shared_look = look_node.node_tree
    shared_look['wfrl_version'] = synth.LOOK_VERSION - 1
    ground = synth.obj(old, 'Ground')
    ground_name, shared_mesh = ground.name, ground.data
    separate = bpy.data.objects.new('Other scene ground', shared_mesh)
    origin.collection.objects.link(separate)

    old_name = old.name
    assert bpy.ops.wfrl.down_synth_enter(recreate=True) == {'FINISHED'}
    scene = window.scene
    assert scene.name == old_name and scene.session_uid != old_uid and synth.validate(scene) == (True, '')
    assert ui.recorder.snapshot_count(scene) == 0 and scene.wfrl_synth.camera_label != '旧相机自定义标签'
    assert not any(item.session_uid == old_uid for item in bpy.data.scenes)
    assert all(name not in bpy.data.objects for name in (blade_name, shadow_name, ground_name))
    assert mesh_name not in bpy.data.meshes
    assert origin.objects.get(shared.name) == shared and separate.data == shared_mesh
    assert look_node.node_tree == shared_look
    assert ui._PREVIOUS_SCENE['name'] == origin.name
    assert bpy.ops.wfrl.down_synth_leave() == {'FINISHED'} and window.scene == origin
    assert bpy.ops.wfrl.down_synth_enter() == {'FINISHED'} and window.scene == scene

    # Scene and group versions alone do not identify the drop, fog and fill interfaces.
    drops = synth.obj(scene, 'Drops').active_material.node_tree.nodes
    drops.remove(drops['Drop field'])
    valid, reason = synth.validate(scene)
    assert not valid and '水滴' in reason and '重新创建' in reason
    look, lights = synth._look_group(), synth._lights_group()
    look.interface.remove(look.interface.items_tree['Fog'])
    look.nodes.remove(look.nodes['FogLight'])
    lights.nodes.remove(lights.nodes['Fill_Falloff'])
    assert bpy.ops.wfrl.down_synth_enter(recreate=True) == {'FINISHED'}
    rebuilt = window.scene
    assert synth.validate(rebuilt)[0]
    assert 'FogLight' in synth._look_group().nodes and 'Fill_Falloff' in synth._lights_group().nodes
    for node_name, subject in (('Fog U', '雾'), ('Fog V', '雾'), ('Sensor sequence', '噪声')):
        assert rebuilt[synth.VERSION_KEY] == synth.SCENE_VERSION
        tree = (synth.obj(rebuilt, 'Fog').active_material.node_tree if subject == '雾'
                else rebuilt.compositing_node_group)
        tree.nodes.remove(tree.nodes[node_name])
        valid, reason = synth.validate(rebuilt)
        assert not valid and subject in reason and '重新创建' in reason, (node_name, reason)
        uid = rebuilt.session_uid
        assert bpy.ops.wfrl.down_synth_enter(recreate=True) == {'FINISHED'}
        rebuilt = window.scene
        assert rebuilt.session_uid != uid and synth.validate(rebuilt) == (True, '')
    return rebuilt


def _procedural_backgrounds(synth, scene, export):
    import bpy

    settings = scene.wfrl_synth
    item = synth.background_of(settings)
    item.texture_seed = 71
    ground, tower = (_image(synth, scene, key) for key in ('Ground', 'Tower'))
    originals = [img.pixels[0] for img in (ground, tower)]
    for img, value in zip((ground, tower), originals):
        img.pixels[0] = 1.0 if value < .5 else 0.0
        img.update()
    assert bpy.ops.wfrl.down_synth_background() == {'FINISHED'}
    for part, img, value in zip(('Ground', 'Tower'), (ground, tower), originals):
        assert _image(synth, scene, part) == img and img.packed_file
        assert abs(img.pixels[0] - value) < 1e-5
    transforms = synth.obj(scene, 'Ground').active_material.node_tree.nodes['BackgroundFit']
    assert tuple(transforms.inputs['Scale'].default_value) == (1, 1, 1)

    def cached(seed):
        return {part for part in ('Ground', 'Tower') if f'{synth.PREFIX}{part}_{seed}' in bpy.data.images}

    both = {'Ground', 'Tower'}
    other = synth.build_scene()
    other_settings = other.wfrl_synth
    other_item = synth.background_of(other_settings)
    with synth.quiet():
        other_item.texture_seed = 71
        other_settings.backgrounds.add().texture_seed = 72
    synth.generate_ground(other, 1)
    item.texture_seed = 73
    assert cached(71) == both and ground.users == tower.users == 0
    assert _image(synth, other).name.endswith('Ground_72')

    with patch.object(export, 'busy', return_value=True):
        other_item.texture_seed = 74
        other_settings.backgrounds[1].texture_seed = 75
        item.texture_seed = 76
        synth.generate_ground(scene)
        synth.prune_background_images()
        assert not bpy.ops.wfrl.down_synth_background.poll()
        assert cached(71) == cached(72) == cached(73) == both
    assert bpy.ops.wfrl.down_synth_background() == {'FINISHED'}
    assert not cached(71) and not cached(73)
    assert cached(72) == both and _image(synth, other).name.endswith('Ground_72')
    item.texture_seed = 78
    assert not cached(76) and cached(78) == both
    assert bpy.ops.wfrl.down_synth_background_add_procedural() == {'FINISHED'}
    assert synth.background_of(settings).texture_seed == 79 and cached(79) == both
    assert bpy.ops.wfrl.down_synth_background_remove() == {'FINISHED'}
    assert not cached(79) and _image(synth, scene).name.endswith('Ground_78')
    synth.remove_scene(other)


def _write_bands(path, width, height, colors):
    import bpy

    image = bpy.data.images.new('Band fixture', width, height, alpha=False)
    pixels = np.ones((height, width, 4), np.float32)
    for index, color in enumerate(colors):
        pixels[:, width * index // len(colors):width * (index + 1) // len(colors), :3] = color
    image.pixels.foreach_set(pixels.ravel())
    image.filepath_raw, image.file_format = str(path), 'PNG'
    image.save()
    bpy.data.images.remove(image)


def _edge_colors(scene, path):
    import bpy

    scene.render.filepath = str(path)
    assert bpy.ops.render.render(write_still=True, scene=scene.name) == {'FINISHED'}
    image = bpy.data.images.load(str(path))
    width, height = image.size
    rgb = np.asarray(image.pixels[:]).reshape(height, width, 4)[height // 2, [width // 10, width * 9 // 10], :3]
    bpy.data.images.remove(image)
    return rgb


def _file_backgrounds(synth, scene, out):
    import bpy

    settings = scene.wfrl_synth
    with synth.quiet():
        settings.stamp = False
        settings.noise = settings.vignette = 0
    synth.apply_look(scene)
    scene.frame_set(1)
    scene.render.resolution_percentage = 5
    scene.eevee.taa_render_samples = 4
    red, green, blue = (1, 0, 0), (0, 1, 0), (0, 0, 1)
    first, second = out / 'first' / 'ground.png', out / 'second' / 'ground.png'
    first.parent.mkdir()
    second.parent.mkdir()
    _write_bands(first, 160, 40, [red])
    decoy = bpy.data.images.load(str(first))
    _write_bands(second, 160, 40, [red, green, blue, red])
    assert bpy.ops.wfrl.down_synth_background_add(filepath=str(second)) == {'FINISHED'}
    selected = synth.background_of(settings)
    selected.show_tower = False
    actual = _image(synth, scene)
    actual.name = synth.PREFIX + 'Ground_999'
    assert selected.fit == 'COVER' and synth.background_info(selected)['fit'] == 'COVER'
    np.testing.assert_allclose(_edge_colors(scene, out / 'cover.png'), [green, blue], atol=.06)
    selected.fit = 'STRETCH'
    assert synth.background_info(selected)['fit'] == 'STRETCH'
    np.testing.assert_allclose(_edge_colors(scene, out / 'stretch.png'), [red, red], atol=.06)

    np.testing.assert_allclose(decoy.pixels[:3], red, atol=.01)
    _write_bands(first, 160, 40, [blue])
    _write_bands(second, 40, 80, [green])
    selected.fit = 'COVER'
    assert bpy.ops.wfrl.down_synth_background() == {'FINISHED'} and _image(synth, scene) == actual
    assert tuple(actual.size) == (40, 80)
    np.testing.assert_allclose(actual.pixels[:3], green, atol=.01)
    np.testing.assert_allclose(decoy.pixels[:3], red, atol=.01)
    nodes = synth.obj(scene, 'Ground').active_material.node_tree.nodes
    sy = .5 / synth.aspect_of(scene)
    np.testing.assert_allclose(nodes['BackgroundFit'].inputs['Scale'].default_value, (1, sy, 1))
    np.testing.assert_allclose(nodes['BackgroundFit'].inputs['Location'].default_value, (0, (1 - sy) / 2, 0))
    # A saved material can have an unmapped image and a valid displayed index.
    nodes.remove(nodes['BackgroundFit'])
    scene.frame_set(2)
    assert nodes['Image'].inputs['Vector'].links[0].from_node == nodes['BackgroundFit']
    assert bpy.ops.wfrl.down_synth_background_remove() == {'FINISHED'}
    assert bpy.data.images.get(actual.name) == actual and bpy.data.images.get(decoy.name) == decoy


def _render_boundary(synth, recorder, scene, out):
    import bpy

    settings = scene.wfrl_synth
    with synth.quiet():
        settings.fps, settings.shutter, settings.motion_blur = 8, 1.5, True
        settings.rolling_shutter_ms = 0
        settings.blur_px = 5.0
        settings.rain, settings.stamp, settings.camera_label = .1, True, 'A'
    first = recorder.snapshot_of(settings)
    second = dict(first, weather_seed=11, camera_label='B', motion_blur=False, shutter=.1, rolling_shutter_ms=20,
                  blur_px=4.0, fps=16, backgrounds=[dict(first['backgrounds'][0], texture_seed=82)])
    for snapshot in (first, second):
        synth.apply_settings(settings, snapshot)
        synth.prepare_backgrounds(scene)
    plan = recorder.build_plan(scene, [first, second], passes=1)
    boundary = plan['segments'][1]['frame_start']
    center = 1 + round(plan['passes'][0]['t_center'] * plan['fps'])
    scene[synth.PLAN_KEY] = json.dumps(plan)
    scene.pop(synth.SEGMENT_KEY, None)
    scene.render.fps = plan['fps']
    scene.frame_start, scene.frame_end = center, boundary + 1
    scene.frame_set(center)
    scene.render.filepath = str(out / 'sample_')
    events, samples = [], defaultdict(list)
    output = None

    def begin(sc, *args):
        nonlocal output
        output = sc.frame_current
        events.append(['render_pre', output])

    def observe(sc, *args):
        if output is None:
            return
        events.append(['frame_change_pre', sc.frame_current, sc.frame_subframe])
        samples[output].append(dict(time=sc.frame_current + sc.frame_subframe, segment=sc[synth.SEGMENT_KEY],
                                    ground=_image(synth, sc).name, label=synth.obj(sc, 'Label').data.body,
                                    stamp=synth.obj(sc, 'Stamp').data.body, weather=sc['_wfrl_weather_frame'],
                                    readout=sc.wfrl_synth.rolling_shutter_ms,
                                    render=(sc.render.fps, sc.render.filter_size, sc.render.use_motion_blur,
                                            sc.render.motion_blur_shutter),
                                    rain_y=synth.obj(sc, 'Rain').data.vertices[0].co.y,
                                    blade_x=synth.obj(sc, 'Blade').data.vertices[0].co.x))

    def end(sc, *args):
        nonlocal output
        events.append(['render_post', sc.frame_current])
        output = None

    handlers = ((bpy.app.handlers.render_pre, begin), (bpy.app.handlers.frame_change_pre, observe),
                (bpy.app.handlers.render_post, end))
    for group, func in handlers:
        group.append(func)
    try:
        assert bpy.ops.render.render(animation=True, scene=scene.name) == {'FINISHED'}
    finally:
        for group, func in handlers:
            group.remove(func)

    assert list(samples) == list(range(center, boundary + 2)), events
    for frame, rows in samples.items():
        segment = int(frame >= boundary)
        seed = (first, second)[segment]['backgrounds'][0]['texture_seed']
        whole = (frame - 1) / plan['fps']
        assert all(row['segment'] == segment and row['label'] == ('A', 'B')[segment] for row in rows), rows
        assert all(row['ground'] == f'{synth.PREFIX}Ground_{seed}' for row in rows), rows
        assert all(row['weather'] == whole and row['stamp'] == synth.stamp_text(settings, whole) for row in rows)
        assert all(row['render'] == (first['fps'], synth.post.AA_FILTER_PX, True, first['shutter']) for row in rows)
        assert all(row['readout'] == (first, second)[segment]['rolling_shutter_ms'] for row in rows)
        assert len({row['rain_y'] for row in rows}) == 1
    times = [row['time'] for row in samples[boundary]]
    assert min(times) < boundary - .5 and max(times) > boundary + .5, events
    assert len({row['blade_x'] for row in samples[center]}) > 1
    scene.frame_set(boundary - 1, subframe=.8)
    assert scene[synth.SEGMENT_KEY] == 0 and settings.camera_label == 'A'
    assert scene['_wfrl_weather_frame'] == (boundary - 2) / plan['fps']
    scene.frame_set(boundary)
    assert settings.camera_label == 'B' and not scene.render.use_motion_blur
    return dict(boundary=boundary, shutter=1.5, samples=times, events=events)


def _record_panel(ui, scene):
    import bpy

    settings = scene.wfrl_synth
    prop = settings.bl_rna.properties['record_passes']
    assert (prop.default, prop.hard_min, prop.hard_max) == (3, 1, 50)
    settings.record_passes = 7
    ui.recorder.start_recording(scene)
    with ui.synth.quiet():
        settings.shutter = .75
        settings.rolling_shutter_ms = 20
    ui.recorder.stop_recording(scene)
    layout = Mock()
    ui.WFRL_PT_DownSynthRecord.draw(SimpleNamespace(layout=layout), bpy.context)
    layout.prop.assert_called_with(settings, 'record_passes')
    layout.label.assert_called_with(text='已记录 2 条设置，导出共 14 次划过')
    assert ui.recorder.render_level_differences(scene) == ['快门']
    alert = layout.row.return_value
    assert alert.alert is True
    assert alert.label.call_args.kwargs['text'] == '快门整段沿用第一条记录'


def _recording_identity(ui, scene):
    import bpy

    recorder, window = ui.recorder, bpy.context.window
    other = ui.synth.build_scene()
    recorder.start_recording(other)
    recorder.stop_recording(other)
    saved = other[recorder.SNAPSHOTS_KEY], other[recorder.STATUS_KEY]
    original_name = scene.name
    assert bpy.ops.wfrl.down_synth_record_start() == {'FINISHED'}
    scene.name = 'Renamed recording owner'
    other.name = original_name
    window.scene = other
    assert recorder.is_recording(scene) and not recorder.is_recording(other)
    assert not bpy.ops.wfrl.down_synth_record_stop.poll()
    other.wfrl_synth.camera_label = 'B'
    recorder.stop_recording(other)
    with patch.object(recorder.time, 'monotonic', return_value=10) as clock:
        scene.wfrl_synth.camera_label = 'A pending'
        recorder._poll()
        clock.return_value = 13
        recorder._poll()
    assert recorder.snapshots(scene)[-1]['camera_label'] == 'A pending'
    window.scene = scene
    scene.wfrl_synth.camera_label = 'A final'
    assert bpy.ops.wfrl.down_synth_record_stop() == {'FINISHED'}
    assert recorder.snapshots(scene)[-1]['camera_label'] == 'A final' and not recorder.is_recording(scene)
    assert (other[recorder.SNAPSHOTS_KEY], other[recorder.STATUS_KEY]) == saved

    recorder.start_recording(other)
    ui.synth.remove_scene(other)
    scene.name = original_name
    assert recorder._poll() is None and not recorder.is_recording(scene)


def main():
    sys.path.append(str(Path(__file__).resolve().parent))
    import _native

    module = _native.addon_module()
    addon = importlib.import_module(module)
    _native.check_addon_root(addon)
    synth = importlib.import_module(module + '.down_synth.scene')
    ui = importlib.import_module(module + '.down_synth.ui')
    write_json = importlib.import_module(module + '.atomic_json').write_json
    out = _native.output_directory()
    addon.register()
    try:
        with patch.object(synth, 'GROUND_HEIGHT', 96):
            scene = _recreate(synth, ui)
            _procedural_backgrounds(synth, scene, ui.export)
            _file_backgrounds(synth, scene, out)
            _record_panel(ui, scene)
            _recording_identity(ui, scene)
            sampling = _render_boundary(synth, ui.recorder, scene, out)
    finally:
        addon.unregister()
    write_json(out / 'result.json', dict(status='PASS', final=True, motion_blur=sampling))
    print('DOWN_SYNTH_UI_PASS', flush=True)


if __name__ == '__main__':
    main()
