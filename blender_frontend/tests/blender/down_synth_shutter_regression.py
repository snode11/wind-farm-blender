"""EEVEE measurements of seeded sensor noise, fog texture and rolling blade readout."""
import json
from itertools import combinations, islice
from pathlib import Path
import sys
from unittest.mock import patch

import bpy
from bpy_extras.object_utils import world_to_camera_view
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
from down_synth_light_regression import OUT, addon, configure, export, recorder, render, synth, write_json


def correlation(a, b):
    return float(np.corrcoef(a.ravel(), b.ravel())[0, 1])


def seed_pixels(scene):
    # Include adjacent large integers, a pair colliding as float32 phase fractions, and shared W addresses.
    seeds = (2, 244002643, 1026, 2**31 - 2, 2**31 - 1)
    frame = 3
    scene.frame_set(frame)
    clean = render(scene, 'clean', noise=0, fog=0)
    np.testing.assert_allclose(clean, .18, atol=.0003)
    noise, clocks = [], []
    for i, seed in enumerate((*seeds, seeds[0])):
        noisy = render(scene, f'sensor_{i}', weather_seed=seed, noise=.25, read_noise=.004)
        noise.append(noisy - clean)
        clock = synth.obj(scene, 'Noise').active_material.node_tree.nodes['Time'].outputs[0].default_value
        assert scene.compositing_node_group.nodes['Exposure time'].outputs[0].default_value == clock
        clocks.append(clock)
    rho = [correlation(a[:, :, 0], b[:, :, 0]) for a, b in combinations(noise[:-1], 2)]
    assert np.max(np.abs(rho)) < .03 and min(float(image.std()) for image in noise) > .04, rho
    np.testing.assert_array_equal(noise[0], noise[-1])

    fog = [render(scene, f'fog_{i}', weather_seed=seed, noise=0, fog=.8, fog_color=(.8, .8, .8))
           for i, seed in enumerate((*seeds, seeds[0]))]
    fog_rho = [correlation(a[:, :, 0], b[:, :, 0]) for a, b in combinations(fog[:-1], 2)]
    assert min(float(image.std()) for image in fog) > .005 and np.max(np.abs(fog_rho)) < .6, fog_rho
    np.testing.assert_array_equal(fog[0], fog[-1])
    far = render(scene, 'far_only', fog_near=0)
    near = render(scene, 'near_only', fog_near=1)
    layer_error = float(np.max(np.abs(far - near)))
    assert layer_error < .001, layer_error
    return dict(seeds=seeds, frame=frame, samples=int(clean[:, :, 0].size), clocks=clocks,
                noise_rho=rho, fog_rho=fog_rho, noise_repeat_max=float(np.abs(noise[0] - noise[-1]).max()),
                fog_repeat_max=float(np.abs(fog[0] - fog[-1]).max()), fog_layer_max_error=layer_error)


def global_reference(scene, state, aspect):
    """Populate the global-shutter strip directly from one pose and the measured outline asset."""
    blade = synth.obj(scene, 'Blade')
    mesh = blade.data
    grid, left, right = synth.shapes.outline(state['level'])
    bend = state['tip_sway'] * synth.shapes.sway_profile(grid)
    x = np.r_[left + bend, right + bend] + state['tip_u'] - aspect / 2
    v = np.tile(state['tip_v'] + grid, 2)
    coordinates = np.column_stack((x, .5 - v, np.full(len(x), synth._Z['blade'])))
    mesh.vertices.foreach_set('co', coordinates.astype(np.float32).ravel())
    depth, level = v - state['tip_v'], state['level']
    for key, values in (('band', synth.shapes.band_coordinate(level, depth)),
                        ('band_mix', np.full(len(x), synth.shapes.band_mix(level))),
                        ('highlight', (.35 + .65 * min(level / 2, 1)) * np.exp(-depth / .10))):
        mesh.attributes[key].data.foreach_set('value', values.astype(np.float32))
    mesh.update()


def left_edge(line):
    i = np.flatnonzero(line > .5)[0]
    return float(i - .5 + (.5 - line[i - 1]) / (line[i] - line[i - 1]))


def shutter_pixels(scene, backdrop):
    readout = 20.
    settings = scene.wfrl_synth
    prop = settings.bl_rna.properties['rolling_shutter_ms']
    assert (prop.default, prop.hard_min, prop.hard_max) == (0., 0., 50.)
    assert '读出时间，待现场相机规格确认' in prop.description
    configure(scene, fog=0, noise=0, track_y=.34, track_slope=0, tip_sway=0, rpm=18, span_deg=30,
              shape_mode='FIXED', level=4, passes=1)
    plan = synth.rebuild_plan(scene)
    entry = plan['passes'][0]
    frame = 1 + round(entry['t_center'] * plan['fps'])
    scene.frame_set(frame)
    backdrop.default_value = (0., 0., 0., 1.)
    global_image = render(scene, 'global')
    with patch.object(synth, '_blade_update', global_reference):
        reference = render(scene, 'global_reference')
    np.testing.assert_array_equal(global_image, reference)
    painted = render(scene, 'painted_readout', rolling_shutter_ms=readout)
    assert np.mean(abs(painted - reference)) > .005
    restored = render(scene, 'restored_global', rolling_shutter_ms=0)
    np.testing.assert_array_equal(restored, reference)

    # Uniform emission makes the half-coverage contour measurable even on a dark painted band.
    blade = synth.obj(scene, 'Blade')
    tree = blade.active_material.node_tree
    color = next(node for node in tree.nodes if node.type == 'EMISSION').inputs['Color']
    tree.links.remove(color.links[0])
    color.default_value = (1., 1., 1., 1.)
    base = render(scene, 'silhouette_global')[:, :, 0]
    projected = []
    def capture(sc, *args):
        mesh_tip = blade.matrix_world @ blade.data.vertices[0].co
        ndc = world_to_camera_view(sc, sc.camera, mesh_tip)
        projected.append([ndc.x * base.shape[1], (1 - ndc.y) * base.shape[0]])

    bpy.app.handlers.render_post.append(capture)
    try:
        rolled = render(scene, 'silhouette_readout', rolling_shutter_ms=readout)[:, :, 0]
    finally:
        bpy.app.handlers.render_post.remove(capture)
    height, width = rolled.shape
    assert (width, height) == (960, 540)
    assert blade.data == synth.obj(scene, 'Shadow').data
    scale = width / plan['aspect']
    scanlines = [int(height * p) for p in (.42, .86)]
    shifts = [left_edge(rolled[r]) - left_edge(base[r]) for r in scanlines]
    expected = [-entry['speed'] * scale * readout / 1000 * r / (height - 1) for r in scanlines]
    shear = shifts[1] - shifts[0]
    shear_expected = expected[1] - expected[0]
    np.testing.assert_allclose(shifts, expected, atol=.6, rtol=0)
    assert abs(shear - shear_expected) < .6, (shear, shear_expected)

    sidecar = export.sidecar(scene, 'shutter.png', 'PNG')
    assert sidecar['imaging']['rolling_shutter_ms'] == readout
    assert sidecar['rolling_shutter']['frame_time_reference'] == 'first_output_row_center'
    record = next(islice(sidecar['frames_state'], frame - 1, None))
    tip = np.array(record['tip_px'])
    proj_error = float(np.linalg.norm(projected[0] - tip))
    assert proj_error < .05, (tip, projected)
    y, x = np.nonzero(rolled > .25)
    raster_tip = [float(np.median(x[y == y.min()])) + .5, float(y.min()) + .5]
    raster_error = float(np.linalg.norm(raster_tip - tip))
    assert raster_error < 2, (raster_tip, tip)
    raster_box = [x.min(), y.min(), x.max() + 1, y.max() + 1]
    np.testing.assert_allclose(record['blade_bbox_px'], raster_box, atol=1.5, rtol=0)
    blurred = render(scene, 'rolling_motion_blur', motion_blur=True, shutter=.5)[:, :, 0]
    r = scanlines[-1]
    transition = [int(np.count_nonzero((image[r] > .05) & (image[r] < .95))) for image in (rolled, blurred)]
    assert transition[1] > transition[0] + 8, transition
    return dict(readout_ms=readout, resolution=[width, height], frame=frame, rows=scanlines,
                horizontal_speed_px_s=-entry['speed'] * scale, shifts_px=shifts, expected_px=expected,
                shear_px=shear, expected_shear_px=shear_expected, tip_px=tip.tolist(), projection_px=projected[0],
                projection_error_px=proj_error, raster_tip_px=raster_tip, raster_error_px=raster_error,
                bbox_px=record['blade_bbox_px'], raster_box_px=list(map(int, raster_box)), blur_transition_px=transition,
                global_max_difference=float(np.max(abs(global_image - reference))),
                restored_max_difference=float(np.max(abs(restored - reference))))


def partial_pass(scene):
    configure(scene, fps=120, rpm=40, span_deg=1, rolling_shutter_ms=50, motion_blur=False)
    plan = synth.rebuild_plan(scene)
    records = export.frame_records(plan, 960, 540, plan['aspect'], 50)
    for record in records:
        t = synth.planning.frame_time(plan, record['frame'])
        box = record.get('blade_bbox_px')
        if box and box[3] - box[1] > 10 and not any(synth.planning.state_at(plan, s)['visible'] for s in (t, t + .05)):
            break
    else:
        raise AssertionError('Expected a pass entirely between the first and last row times')
    scene.frame_set(record['frame'])
    captured = render(scene, 'mid_readout_pass')[:, :, 0]
    global_image = render(scene, 'mid_readout_global', rolling_shutter_ms=0)
    assert global_image.max() < .001
    y, x = np.nonzero(captured > .25)
    assert len(x) > 100 and captured[:int(box[1]) - 2].max() < .001
    np.testing.assert_allclose([y.min(), y.max() + 1], [box[1], box[3]], atol=1.5)
    return dict(frame=record['frame'], foreground_pixels=len(x), bbox_px=box,
                raster_rows=[int(y.min()), int(y.max())], global_max=float(global_image.max()))


def recorded_readout(scene, backdrop):
    size = (320, 180)
    backdrop.default_value = (.18, .18, .18, 1.)
    configure(scene, fps=8, rpm=18, span_deg=30, shutter=1.5, motion_blur=True, weather_seed=12, rolling_shutter_ms=0,
              noise=.2, track_y=.34, track_slope=0, tip_sway=0)
    first = recorder.snapshot_of(scene.wfrl_synth)
    second = dict(first, weather_seed=1729, rolling_shutter_ms=20)
    del first['rolling_shutter_ms']  # A saved snapshot without a readout uses a global shutter.
    recorder._store(scene, [first, second])
    joined = recorder.build_plan(scene, [first, second], 1)
    last_pass = joined['passes'][1]
    target = 1 + round(last_pass['t_center'] * joined['fps'])
    scale, offset = export.frame_mapping(joined['aspect'], *size)
    row = int(last_pass['track_y'] * scale + offset)
    subframes = []
    def measure(sc, *args):
        if synth._RENDER_FRAMES.get(sc.as_pointer()) != target:
            return
        sample = sc.frame_current + sc.frame_subframe
        t = synth.planning.frame_time(joined, sample) + .020 * row / (size[1] - 1)
        state = synth.planning.state_at(joined, t)
        if state['visible']:
            blade = synth.obj(sc, 'Blade')
            x = blade.data.vertices[0].co.x + joined['aspect'] / 2
            subframes.append((sample, float(abs(x - state['tip_u']) * scale)))

    bpy.app.handlers.frame_change_pre.append(measure)
    try:
        with patch.dict(export.EXPORT_SIZES, TEST=size):
            ok, output = recorder.export_recording(bpy.context, scene, str(OUT / 'recorded.png'), 'PNG', 'TEST', passes=1)
        assert ok, output
    finally:
        bpy.app.handlers.frame_change_pre.remove(measure)
    meta = json.loads((OUT / 'recorded.json').read_text(encoding='utf-8'))
    assert [s['imaging']['rolling_shutter_ms'] for s in meta['segments']] == [0., 20.]
    assert meta['rolling_shutter']['frame_time_reference'] == 'first_output_row_center'
    assert meta['frames_state'][target - 1]['blade_bbox_px']
    assert len({s for s, _ in subframes}) > 1 and max(e for _, e in subframes) < .05, subframes
    # The animation compositor stages the next segment while the scene can still hold the previous seed.
    scene[synth.PLAN_KEY] = json.dumps(joined)
    scene.frame_set(1)
    boundary = joined['segments'][1]['frame_start']
    synth._stage_post(scene, boundary)
    staged = scene.compositing_node_group.nodes['Exposure time'].outputs[0].default_value
    scene.frame_set(boundary)
    clock = synth.obj(scene, 'Noise').active_material.node_tree.nodes['Time'].outputs[0].default_value
    expected = 37 * (boundary - 1) / joined['fps'] + (synth._weather_key(second['weather_seed']) & 1023)
    assert staged == clock == np.float32(expected)
    from down_synth_look_regression import _pixels, _standard_png
    scene.render.resolution_x, scene.render.resolution_y = size
    still = _standard_png(scene, OUT, 'boundary_still')
    animation = _pixels(Path(output) / f'frame_{boundary:04}.png')
    np.testing.assert_array_equal(still, animation)
    return dict(boundary=boundary, staged_clock=staged, frames=meta['frames'], readout_ms=[0., 20.],
                subframe_samples=len(subframes), subframe_max_error_px=max(e for _, e in subframes),
                boundary_pixel_max_error=float(abs(still - animation).max()))


def main():
    addon.register()
    try:
        with patch.object(synth, 'GROUND_HEIGHT', 96):
            scene = synth.build_scene(672, 380)
            bpy.context.window.scene = scene
            synth.ensure_backgrounds(scene.wfrl_synth)
            scene.wfrl_synth.backgrounds[0].show_tower = False
            synth.generate_ground(scene)
            synth.rebuild_plan(scene)
            scene.render.resolution_x, scene.render.resolution_y = 960, 540
            scene.render.image_settings.file_format = 'OPEN_EXR'
            scene.render.image_settings.color_depth = '32'
            scene.render.dither_intensity = 0
            configure(scene, stamp=False, vignette=0, blur_px=.5, motion_blur=False)
            material, n = synth._material('Uniform backdrop')
            backdrop = n.node('ShaderNodeRGB').outputs[0]
            backdrop.default_value = (.18, .18, .18, 1.)
            synth._emit(n, backdrop, look=False)
            synth._plane(scene, 'Uniform backdrop', .003, material, synth.aspect_of(scene), .1)
            results = dict(seed=seed_pixels(scene), blade=shutter_pixels(scene, backdrop), partial_pass=partial_pass(scene),
                           recording=recorded_readout(scene, backdrop))
    finally:
        addon.unregister()
    write_json(OUT / 'result.json', dict(status='PASS', final=True, **results))
    print('DOWN_SYNTH_SHUTTER_PASS', flush=True)


if __name__ == '__main__':
    main()
