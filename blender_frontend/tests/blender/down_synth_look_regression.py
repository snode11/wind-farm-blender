"""EEVEE pixel measurements for the Down synth sensor and its full-frame blur scale."""
from datetime import datetime, timedelta
import importlib
import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
import _native


def _chart(scene, synth):
    """Four edge-to-edge emission patches under camera post-processing, using the scene's exposure."""
    aspect = synth.aspect_of(scene)
    edges = np.linspace(-aspect / 2, aspect / 2, 5)
    edges[0] -= .05
    edges[-1] += .05
    colors = []
    for i, (left, right) in enumerate(zip(edges, edges[1:])):
        material, nodes = synth._material(f'Chart patch {i}')
        color = nodes.node('ShaderNodeRGB').outputs[0]
        synth._emit(nodes, color)
        vertices = [(left, -.55, .025), (right, -.55, .025), (right, .55, .025), (left, .55, .025)]
        synth._mesh_object(scene, material.name, vertices, [(0, 1, 2, 3)], material)
        colors.append(color)
    return colors


def _set_colors(chart, colors):
    for socket, rgb in zip(chart, colors, strict=True):
        socket.default_value = (*rgb, 1.0)


def _pixels(path, *, linear=True):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        rgba = np.empty((height, width, 4), dtype=np.float32)
        image.pixels.foreach_get(rgba.ravel())
        rgb = rgba[:, :, :3]
        if linear and path.suffix == '.png':
            # Image.pixels exposes normalized file samples for an 8-bit Standard / sRGB PNG.
            assert not image.is_float and image.colorspace_settings.name == 'sRGB'
            return np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
        return rgb
    finally:
        bpy.data.images.remove(image)


def _linear_still(scene, out, name):
    path = out / (name + '.exr')
    render = scene.render
    render.image_settings.file_format = 'OPEN_EXR'
    render.image_settings.color_depth = '32'
    render.filepath = str(path)
    with bpy.context.temp_override(scene=scene):
        assert bpy.ops.render.render(write_still=True, scene=scene.name) == {'FINISHED'}
    return _pixels(path)


def _standard_png(scene, out, name, *, linear=True):
    path = out / (name + '.png')
    scene.render.image_settings.file_format = 'PNG'
    scene.render.image_settings.color_depth = '8'
    scene.render.filepath = str(path)
    with bpy.context.temp_override(scene=scene):
        assert bpy.ops.render.render(write_still=True, scene=scene.name) == {'FINISHED'}
    return _pixels(path, linear=linear)


def _vignette(scene, chart, out):
    _set_colors(chart, [(.5, .5, .5)] * 4)
    scene.wfrl_synth.vignette = 1
    pixels = _linear_still(scene, out, 'vignette')[:, :, 0]
    h, w = pixels.shape
    # The aperture includes a 0.01 frame-height margin on each side.
    corner_r = np.hypot(.5 * 1.77 * (w / h) / (w / h + .02), .5 / 1.02)
    radii = np.array([0, .15, .30, .34, .45, .60, .75, .90, corner_r * .99])
    offsets = (radii / corner_r)[:, None] * ((w - 1) / 2, (h - 1) / 2)
    diagonals = []
    for signs in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        x, y = np.rint(((w - 1) / 2, (h - 1) / 2) + offsets * signs).astype(int).T
        values = pixels[y, x]
        expected = .5 * (1 - (np.maximum(radii - .35, 0) / .75) ** 2)
        np.testing.assert_allclose(values, expected, atol=.004)
        np.testing.assert_allclose(values[:4], .5, atol=.0006)
        assert np.all(np.diff(values[3:]) < 0), values
        diagonals.append(values.tolist())
    corners = pixels[[0, 0, -1, -1], [0, -1, 0, -1]]
    assert np.max(corners) <= pixels.min() + .001 and np.max(corners) < diagonals[0][-1], corners
    scene.wfrl_synth.contrast = -.3
    graded = _linear_still(scene, out, 'graded_vignette')[:, :, 0]
    error = float(np.max(abs(graded - (.18 + .7 * (pixels - .18)))))
    assert error < .0001, error
    scene.wfrl_synth.contrast = 0
    scene.wfrl_synth.vignette = 0
    return dict(radius=radii.tolist(), diagonals=diagonals, corners=corners.tolist(), grade_max_error=error)


def _patches(rgb):
    h, w = rgb.shape[:2]
    return [rgb[8:h - 8, i * w // 4 + 8:(i + 1) * w // 4 - 8] for i in range(4)]


def _configure(synth, scene, **values):
    with synth.quiet():
        for key, value in values.items():
            setattr(scene.wfrl_synth, key, value)
    synth.apply_look(scene)


def _expected(levels, noise, read):
    total = .18 * noise
    r = min(read, total)
    return np.sqrt((total ** 2 - r ** 2) / .18 * np.asarray(levels) + r ** 2)


def _correlation(a, b):
    return float(np.corrcoef(a.ravel(), b.ravel())[0, 1])


def _noise(synth, scene, chart, out):
    levels = np.array([0, .02, .18, .375])
    _set_colors(chart, [(v, v, v) for v in levels])
    _configure(synth, scene, blur_px=9, read_noise=.006, noise=0)
    edges = [_edge_width(_linear_still(scene, out, 'noise_off_blur_9'))]
    scene.wfrl_synth.blur_px = 12
    clean = _linear_still(scene, out, 'noise_off')
    edges.append(_edge_width(clean))
    assert min(edges) >= 3 and edges[1] > edges[0], edges
    base = _patches(clean[:, :, 0])
    baseline = np.array([v.mean(dtype=np.float64) for v in base])
    np.testing.assert_allclose(baseline, levels, atol=.00015)
    records = []
    for amount in (.15, .30, .60):
        scene.wfrl_synth.noise = amount
        patches = _patches(_linear_still(scene, out, f'noise_{amount}')[:, :, 0])
        means = np.array([v.mean(dtype=np.float64) for v in patches])
        stds = np.array([v.std(dtype=np.float64) for v in patches])
        expected = _expected(baseline, amount, .006)
        np.testing.assert_allclose(means[1:], baseline[1:], rtol=.01, atol=0)
        assert abs(means[0]) < .01 * .006
        np.testing.assert_allclose(stds, expected, rtol=.05, atol=0)
        adjacent = [[_correlation(p[1:], p[:-1]), _correlation(p[:, 1:], p[:, :-1])] for p in patches]
        assert np.max(np.abs(adjacent)) < .03, adjacent
        records.append(dict(noise=amount, mean=means.tolist(), std=stds.tolist(), expected=expected.tolist(),
                            adjacent=adjacent))

    scene.wfrl_synth.blur_px = 9
    other = _patches(_linear_still(scene, out, 'noise_blur_9')[:, :, 0])
    blur_difference = max(float(np.max(np.abs(a - b))) for a, b in zip(patches, other))
    assert blur_difference < 2e-6, blur_difference
    scene.frame_set(2)
    other = _patches(_linear_still(scene, out, 'noise_frame_2')[:, :, 0])
    temporal = [_correlation(a, b) for a, b in zip(patches, other)]
    assert np.max(np.abs(temporal)) < .03, temporal
    scene.frame_set(1)
    render = scene.render
    size = render.resolution_x, render.resolution_y
    render.resolution_x, render.resolution_y = 2688, 1520
    try:
        far_right = _linear_still(scene, out, 'noise_full_width')[12:-12, 2056:-12, 0]
        right_corr = _correlation(far_right[:, 1:], far_right[:, :-1])
        assert abs(right_corr) < .03
        np.testing.assert_allclose(far_right.std(dtype=np.float64), _expected(.375, .60, .006), rtol=.05)
    finally:
        render.resolution_x, render.resolution_y = size

    preset_rows = {}
    for name, preset in synth.PRESETS.items():
        n, r = preset['noise'], preset['read_noise']
        _configure(synth, scene, noise=n, read_noise=r)
        patches = _patches(_linear_still(scene, out, 'noise_' + name)[:, :, 0])
        std = np.array([p.std(dtype=np.float64) for p in patches])
        np.testing.assert_allclose(std, _expected(baseline, n, r), rtol=.05, atol=0)
        png = _patches(_standard_png(scene, out, 'noise_' + name)[:, :, 0])
        np.testing.assert_allclose([p.std(dtype=np.float64) for p in png[1:3]],
                                   _expected(baseline[1:3], n, r), rtol=.05, atol=0, err_msg=name)
        np.testing.assert_allclose([p.mean(dtype=np.float64) for p in png[1:3]], baseline[1:3],
                                   rtol=.01, atol=0, err_msg=name)
        preset_rows[name] = dict(noise=n, read_noise=r, grey18=float(std[2]), grey02=float(std[1]),
                                 png18=float(png[2].std(dtype=np.float64)), png02=float(png[1].std(dtype=np.float64)),
                                 black_signed_mean=float(patches[0].mean(dtype=np.float64)),
                                 black_png_mean=float(png[0].mean(dtype=np.float64)),
                                 grey02_png_mean=float(png[1].mean(dtype=np.float64)))
        assert png[0].min() == 0
    # Clipping a centered triangular read offset to black gives a mean of r / sqrt(6).
    clipped = preset_rows['NIGHT_IR']['black_png_mean']
    expected = preset_rows['NIGHT_IR']['read_noise'] / np.sqrt(6)
    np.testing.assert_allclose(clipped, expected, rtol=.05)
    scene.wfrl_synth.noise = 0
    return dict(levels=baseline.tolist(), records=records, blur_px=[9, 12], edge_px=edges,
                blur_max_difference=blur_difference, frame_correlation=temporal, full_width_correlation=right_corr,
                presets=preset_rows,
                black_png=dict(preset='NIGHT_IR', mean=clipped, expected=float(expected)))


def _global_contrast(synth, scene, out):
    settings = scene.wfrl_synth
    with synth.quiet():
        settings.shape_mode, settings.level, settings.passes = 'FIXED', 0, 1
        settings.track_y, settings.tip_sway = .35, 0
    plan = synth.rebuild_plan(scene)
    scene.frame_set(1 + round(plan['passes'][0]['t_center'] * plan['fps']))
    state = synth.planning.state_at(plan, synth.planning.frame_time(plan, scene.frame_current))
    u = state['tip_u']
    _configure(synth, scene, noise=0, vignette=0, gain=.5, fill_light=True, fill_intensity=.5,
               fill_x=(u + .16) / synth.aspect_of(scene), fill_y=.5, fill_height=1.45, fill_width=.17,
               fill_angle_deg=0, fill_softness=.025, tower_light=0, shadow_offset=(0, -.35), shadow_strength=1)
    # Equal surface reflectance measured outside the beam, on the tower and under a full blade shadow.
    for key in ('Ground', 'Tower'):
        tree = synth.obj(scene, key).active_material.node_tree
        look = next(n for n in tree.nodes if n.type == 'GROUP' and n.node_tree == synth._look_group())
        socket = look.inputs['Color']
        tree.links.remove(socket.links[0])
        socket.default_value = (.22, .22, .22, 1)

    points = [(u - .22, .27), (1.65, .10), (u + .16, .27)]

    def measure(name):
        rgb = _linear_still(scene, out, name)[::-1]
        height = rgb.shape[0]
        return np.array([rgb[int(y * height) - 2:int(y * height) + 3,
                             int(x * height) - 2:int(x * height) + 3].mean(dtype=np.float64) for x, y in points])

    reference = measure('contrast_baseline')
    np.testing.assert_allclose(reference, .11, atol=.001)
    scene.wfrl_synth.shadow_strength = 0
    unshadowed = measure('contrast_unshadowed')
    assert unshadowed[2] > reference[2] + .08
    scene.wfrl_synth.shadow_strength = 1
    rows = {}
    for contrast in (-.30, .40):
        scene.wfrl_synth.contrast = contrast
        actual = measure('global_contrast_' + str(contrast))
        np.testing.assert_allclose(actual, .18 + (1 + contrast) * (reference - .18), atol=.001)
        rows[str(contrast)] = actual.tolist()
    _configure(synth, scene, contrast=0, gain=1, fill_light=False)
    return dict(regions=['ground', 'tower', 'shadow'], baseline=reference.tolist(), unshadowed=unshadowed.tolist(),
                graded=rows)


def _stroke_width(mask):
    # Interpolate the 10% and 90% crossings of fully covered horizontal stroke entries.
    widths = []
    for row in mask:
        for i in np.flatnonzero((row[:-1] < .1) & (row[1:] >= .1)):
            j = i
            while j < len(row) - 1 and row[j] < .9 and row[j + 1] > row[j]:
                j += 1
            if row[j] >= .9:
                low = i + (.1 - row[i]) / (row[i + 1] - row[i])
                high = j - 1 + (.9 - row[j - 1]) / (row[j] - row[j - 1])
                widths.append(high - low)
    assert len(widths) > 20, len(widths)
    return float(np.median(widths))


def _osd(synth, scene, chart, out):
    _set_colors(chart, [(.08, .08, .08)] * 4)
    _configure(synth, scene, stamp=False, camera_label='HHHHH', noise=0, contrast=0, blur_px=1.5)
    base = _linear_still(scene, out, 'osd_base')
    scene.wfrl_synth.stamp = True
    clean = _linear_still(scene, out, 'osd_clean')
    ink = synth.srgb_to_linear(236)
    mask = (clean[:, :, 0] - base[:, :, 0]) / (ink - base[:, :, 0])
    h, w = mask.shape
    boxes = ((slice(9*h//10, h), slice(0, w//2)), (slice(9*h//10, h), slice(w//2, w)))
    assert np.count_nonzero(mask[:9*h//10] > .01) == 0
    widths = [[_stroke_width(mask[box])] for box in boxes]
    scene.wfrl_synth.blur_px = 8
    wide = _linear_still(scene, out, 'osd_wide')
    wide_mask = (wide[:, :, 0] - base[:, :, 0]) / (ink - base[:, :, 0])
    for widths_at_box, box in zip(widths, boxes):
        widths_at_box.append(_stroke_width(wide_mask[box]))
        assert abs(widths_at_box[0] - widths_at_box[1]) < .5
    np.testing.assert_allclose(wide_mask, mask, atol=.0001)
    _configure(synth, scene, stamp=False, tint=(1.6, .5, .8), saturation=.25, contrast=-.4, noise=.30,
               read_noise=.006)
    errors = []
    for frame in (1, 2):
        scene.frame_set(frame)
        scene.wfrl_synth.stamp = False
        background = _linear_still(scene, out, f'osd_noisy_background_{frame}')
        scene.wfrl_synth.stamp = True
        result = _linear_still(scene, out, f'osd_noisy_{frame}')
        # During these two frames the timestamp must represent the same second.
        expected = background + mask[:, :, None] * (ink - background)
        errors.append(float(np.max(np.abs(result - expected))))
        assert errors[-1] < .001, errors
        for box in boxes:
            solid = result[box][mask[box] > .99999]
            assert len(solid) > 50
            np.testing.assert_allclose(solid, ink, atol=.0001)
    _configure(synth, scene, stamp=False, tint=(1, 1, 1), saturation=1, contrast=0, noise=0)
    scene.frame_set(1)
    return dict(blur_px=[1.5, 8], transition_px=dict(stamp=widths[0], label=widths[1]), alpha_over_max_error=errors)


def _saturation(scene, chart, out):
    colors = np.array([(1, 0, 0), (0, 1, 0), (0, 0, 1), (.28, .40, .65)])
    _set_colors(chart, colors)
    luma = (colors @ [.2126, .7152, .0722])[:, None]
    samples = {}
    for amount in (0, .5, 1, 1.5):
        scene.wfrl_synth.saturation = amount
        patches = _patches(_linear_still(scene, out, f'saturation_{amount}'))
        rgb = np.array([p.mean(axis=(0, 1), dtype=np.float64) for p in patches])
        expected = luma + amount * (colors - luma)
        np.testing.assert_allclose(rgb, expected, atol=.001)
        samples[str(amount)] = rgb.tolist()
    scene.wfrl_synth.saturation = 1
    return samples


def _edge_width(rgb, *, tolerance=.002):
    h, w = rgb.shape[:2]
    profile = rgb[h // 4:3 * h // 4, w // 2 - 24:w // 2 + 24, 0].mean(axis=0, dtype=np.float64)
    profile = (profile - profile[:5].mean()) / (profile[-5:].mean() - profile[:5].mean())
    assert np.all(np.diff(profile) >= -tolerance), profile
    low, high = np.interp([.1, .9], profile, np.arange(len(profile)))
    return float(high - low)


def _blur(scene, synth, export, recorder, chart, out):
    _set_colors(chart, [(0, 0, 0)] * 2 + [(1, 1, 1)] * 2)
    _configure(synth, scene, fps=1, length_mode='DURATION', duration_s=1, blur_px=8, noise=0, motion_blur=False)
    render = scene.render
    scene.view_settings.view_transform = 'Standard'
    assert scene.eevee.taa_render_samples == 16
    assert render.filter_size == synth.post.AA_FILTER_PX
    saved = 3.125
    render.filter_size, render.use_compositing = saved, False
    rows = []
    for scale in ('100', '50'):
        recorded_settings = []

        def capture(sc, *args):
            recorded_settings.append((sc.render.filter_size, sc.render.use_compositing))

        bpy.app.handlers.render_pre.append(capture)
        try:
            ok, output = export.start(bpy.context, scene, str(out / f'edge_{scale}.png'), 'PNG', scale)
        finally:
            bpy.app.handlers.render_pre.remove(capture)
        assert ok, output
        assert recorded_settings == [(synth.post.AA_FILTER_PX, True)], recorded_settings
        assert render.filter_size == saved and not render.use_compositing
        rgb = _pixels(Path(output) / 'frame_0001.png')
        width, height = export.EXPORT_SIZES[scale]
        assert rgb.shape[:2] == (height, width), rgb.shape
        edge = _edge_width(rgb)
        rows.append(dict(width=width, edge_px=edge, full_frame_px=edge * 2688 / width))
    assert abs(rows[0]['edge_px'] - 5.95) < .5, rows
    assert abs(rows[0]['full_frame_px'] - rows[1]['full_frame_px']) < 1.0, rows
    recorder.start_recording(scene)
    recorder.stop_recording(scene)
    with patch.object(export, '_render', side_effect=RuntimeError('render interrupted')):
        for submit in (export.start, recorder.export_recording):
            ok, message = submit(bpy.context, scene, str(out / 'interrupted.png'), 'PNG', '50')
            assert not ok and 'render interrupted' in message, message
            assert render.filter_size == saved and not render.use_compositing and not export.busy()
    return dict(aa_filter=synth.post.AA_FILTER_PX, exports=rows, restored_after_error=['plain', 'recorded'])


def _recorded_still(scene, synth, recorder, first, second, animation, out):
    plan = recorder.build_plan(scene, [first, second], passes=1)
    boundary = plan['segments'][1]['frame_start']
    fps = plan['fps']
    # Two adjacent frames in segment two straddle a displayed second.
    target = 1 + ((boundary - 1) // fps + 1) * fps
    assert boundary <= target - 1 < target <= plan['frames']
    start = datetime.fromisoformat(second['stamp_start'])
    saved_plan = scene[synth.PLAN_KEY]
    saved_range = scene.frame_start, scene.frame_end
    scene[synth.PLAN_KEY] = json.dumps(plan)
    scene.pop(synth.SEGMENT_KEY, None)
    scene.frame_start, scene.frame_end = 1, plan['frames']
    images, stamps, seeds = [], [], []
    try:
        for i, frame in enumerate((target, target - 1, target)):
            scene.frame_set(frame)
            image = _standard_png(scene, out, f'recorded_still_{i}')
            assert scene.frame_current == frame and scene[synth.SEGMENT_KEY] == 1
            nodes = scene.compositing_node_group.nodes
            text = nodes['Stamp'].inputs['String'].default_value
            moment = start + timedelta(seconds=(frame - 1) // fps)
            assert text.startswith(moment.strftime('%Y-%m-%d')) and text.endswith(moment.strftime('%H:%M:%S')), text
            seed = nodes['Exposure time'].outputs[0].default_value
            clock = synth.obj(scene, 'Noise').active_material.node_tree.nodes['Time'].outputs[0].default_value
            assert seed == clock == 37 * (frame - 1) / fps
            reference = _pixels(animation / f'frame_{frame:04}.png')
            np.testing.assert_array_equal(_patches(image)[-1][:image.shape[0]//2],
                                          _patches(reference)[-1][:image.shape[0]//2])
            images.append(image)
            stamps.append(text)
            seeds.append(seed)
    finally:
        scene[synth.PLAN_KEY] = saved_plan
        scene.pop(synth.SEGMENT_KEY, None)
        scene.frame_start, scene.frame_end = saved_range

    patches = [_patches(image)[-1][:image.shape[0]//2] for image in images]
    means = patches[0].mean(axis=(0, 1), dtype=np.float64)
    std = patches[0].std(axis=(0, 1), dtype=np.float64)
    expected = (.18 + (1 + second['contrast']) * (.375 - .18)) * np.asarray(second['tint'])
    np.testing.assert_allclose(means, expected, atol=.003)
    np.testing.assert_allclose(std, _expected(expected, second['noise'], second['read_noise']), rtol=.05)
    corr = _correlation(patches[0][:, :, 0], patches[1][:, :, 0])
    assert abs(corr) < .03
    np.testing.assert_array_equal(patches[0], patches[2])

    # Render the expected clock face at time zero for an independent glyph mask.
    moment = start + timedelta(seconds=(target - 1) // fps)
    scene.frame_set(1)
    synth.apply_settings(scene.wfrl_synth, dict(second, stamp_start=moment.isoformat(' '), motion_blur=False, noise=0))
    synth.apply_look(scene)
    template = _standard_png(scene, out, 'expected_clock_face')

    def stamp_mask(image):
        h, w = image.shape[:2]
        return image[9*h//10:, :w//2, 0] > synth.srgb_to_linear(236) - .002

    mask = stamp_mask(template)
    errors = [int(np.count_nonzero(stamp_mask(image) != mask)) for image in images]
    ink = int(mask.sum())
    assert ink > 50 and max(errors[0], errors[2]) < .01 * ink < errors[1], errors
    return dict(frames=[target, target - 1, target], timestamps=stamps, seeds=seeds, mean=means.tolist(),
                std=std.tolist(), edge_px=_edge_width(images[0], tolerance=.035), adjacent_correlation=corr,
                repeat_max_error=float(np.max(abs(patches[0] - patches[2]))), stamp_ink_pixels=ink,
                stamp_mask_differences=errors)


def _recorded_post(scene, synth, export, recorder, chart, out):

    _set_colors(chart, [(.02,) * 3, (.18,) * 3, (.6,) * 3, (.375,) * 3])
    _configure(synth, scene, fps=4, motion_blur=True, shutter=1.5, blur_px=1.5, noise=0, read_noise=.002)
    first = recorder.snapshot_of(scene.wfrl_synth)
    second = dict(first, noise=.12, read_noise=.008, blur_px=12, contrast=-.30, tint=[.85, 1.1, .7],
                  stamp=True, stamp_start='2031-01-02 03:04:58', camera_label='HHHHH')
    recorder._store(scene, [first, second])
    assert recorder.render_level_differences(scene) == []
    ok, output = recorder.export_recording(bpy.context, scene, str(out / 'segments.png'), 'PNG', '50', passes=1)
    assert ok, output
    meta = json.loads((out / 'segments.json').read_text(encoding='utf-8'))
    for segment, snapshot in zip(meta['segments'], (first, second), strict=True):
        np.testing.assert_allclose(segment['imaging']['read_noise'], snapshot['read_noise'], rtol=1e-6)
    boundary = meta['segments'][1]['frame_start']
    rows, noisy = [], []
    for frame in (boundary - 1, boundary, boundary + 1):
        image = _pixels(Path(output) / f'frame_{frame:04}.png')
        p = _patches(image)[-1]
        p = p[:len(p) * 3 // 4]
        means = p.mean(axis=(0, 1), dtype=np.float64)
        std = p.std(axis=(0, 1), dtype=np.float64)
        edge = _edge_width(image, tolerance=.035)
        h, w = image.shape[:2]
        ink = synth.srgb_to_linear(236)
        ink_counts = [int(np.count_nonzero(np.all(abs(part - ink) < .0005, axis=2))) for part in
                      (image[9*h//10:, :w//2], image[9*h//10:, w//2:])]
        rows.append(dict(frame=frame, mean=means.tolist(), std=std.tolist(), edge_px=edge, text_pixels=ink_counts))
        if frame < boundary:
            np.testing.assert_allclose(means, .375, atol=.004)
            assert max(std) < .001
            assert max(ink_counts) == 0
        else:
            expected = (.18 + .7 * (.375 - .18)) * np.asarray(second['tint'])
            np.testing.assert_allclose(means, expected, atol=.003)
            np.testing.assert_allclose(std, _expected(expected, second['noise'], second['read_noise']), rtol=.05)
            assert edge > rows[0]['edge_px'] + 1.5, rows
            assert min(ink_counts) > 50, ink_counts
            noisy.append(p[:, :, 0])
    corr = _correlation(*noisy)
    assert abs(corr) < .03
    synth.apply_settings(scene.wfrl_synth, dict(second, motion_blur=False))
    scene.frame_set(boundary)
    synth.apply_look(scene)
    still = _standard_png(scene, out, 'segment_boundary_without_motion_blur', linear=False)
    at_cut = _pixels(Path(output) / f'frame_{boundary:04}.png', linear=False)
    # Compare the actual 8-bit samples, including rounding at quantization boundaries.
    codes = np.rint(abs(still - at_cut) * 255)
    changed = int(np.count_nonzero(codes))
    assert codes.max() <= 1 and changed < .0001 * codes.size, (codes.max(), changed, codes.size)
    timeline = _recorded_still(scene, synth, recorder, first, second, Path(output), out)
    assert timeline['edge_px'] > rows[0]['edge_px'] + 1.5, timeline
    synth.apply_settings(scene.wfrl_synth, first)
    synth.apply_look(scene)
    return dict(boundary=boundary, frames=rows, next_frame_correlation=corr, timeline_still=timeline,
                shutter_max_code_difference=int(codes.max()), shutter_changed_channels=changed,
                shutter_total_channels=int(codes.size))


def main():
    module = _native.addon_module()
    addon = importlib.import_module(module)
    _native.check_addon_root(addon)
    synth = importlib.import_module(module + '.down_synth.scene')
    export = importlib.import_module(module + '.down_synth.export')
    recorder = importlib.import_module(module + '.down_synth.recorder')
    write_json = importlib.import_module(module + '.atomic_json').write_json
    out = _native.output_directory()
    addon.register()
    try:
        with patch.object(synth, 'GROUND_HEIGHT', 96):
            scene = synth.build_scene(1344, 760)
            scene.render.dither_intensity = 0
            with synth.quiet():
                settings = scene.wfrl_synth
                settings.stamp = False
                settings.noise = settings.vignette = 0
            synth.ensure_backgrounds(settings)
            synth.rebuild_plan(scene)
            synth.apply_look(scene)
            result = dict(contrast=_global_contrast(synth, scene, out))
            _configure(synth, scene, fps=4, length_mode='DURATION', duration_s=1, blur_px=12)
            synth.rebuild_plan(scene)
            chart = _chart(scene, synth)
            result.update(vignette=_vignette(scene, chart, out), noise=_noise(synth, scene, chart, out),
                          saturation=_saturation(scene, chart, out), osd=_osd(synth, scene, chart, out),
                          recorded=_recorded_post(scene, synth, export, recorder, chart, out),
                          blur=_blur(scene, synth, export, recorder, chart, out))
    finally:
        addon.unregister()
    write_json(out / 'result.json', dict(status='PASS', final=True, **result))
    print('DOWN_SYNTH_LOOK_PASS', flush=True)


if __name__ == '__main__':
    main()
