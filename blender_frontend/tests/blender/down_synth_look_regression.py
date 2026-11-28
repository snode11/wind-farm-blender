"""EEVEE pixel measurements for the Down synth sensor and its full-frame blur scale."""
import importlib
from pathlib import Path
import sys
from unittest.mock import patch

import bpy
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
import _native


def _chart(scene, synth):
    """Four edge-to-edge emission patches under the sensor planes, using the scene's Look group."""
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


def _pixels(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        rgba = np.empty((height, width, 4), dtype=np.float32)
        image.pixels.foreach_get(rgba.ravel())
        return rgba[:, :, :3]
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


def _vignette(scene, chart, out):
    _set_colors(chart, [(.5, .5, .5)] * 4)
    scene.wfrl_synth.vignette = 1
    pixels = _linear_still(scene, out, 'vignette')[:, :, 0]
    h, w = pixels.shape
    # UVs span the sensor plane including its 0.01 frame-height margin on each side.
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
    scene.wfrl_synth.vignette = 0
    return dict(radius=radii.tolist(), diagonals=diagonals, corners=corners.tolist())


def _patches(rgb):
    h, w = rgb.shape[:2]
    return [rgb[8:h - 8, i * w // 4 + 8:(i + 1) * w // 4 - 8] for i in range(4)]


def _noise(scene, chart, out):
    levels = np.array([.015625, .125, .375, .625])
    _set_colors(chart, [(v, v, v) for v in levels])
    records = []
    for amount in (0, .15, .30, .60):
        scene.wfrl_synth.noise = amount
        rgb = _linear_still(scene, out, f'noise_{amount}')
        patches = _patches(rgb[:, :, 0])
        means = np.array([v.mean(dtype=np.float64) for v in patches])
        stds = np.array([v.std(dtype=np.float64) for v in patches])
        records.append(dict(amount=amount, mean=means.tolist(), std=stds.tolist()))
        if amount == 0:
            np.testing.assert_allclose(means, levels, atol=.0003)
            np.testing.assert_allclose(stds, 0, atol=.0001)
        else:
            np.testing.assert_allclose(means, records[0]['mean'], rtol=.01, atol=0)
            expected_std = amount * np.hypot(levels, .01) / np.sqrt(3)
            np.testing.assert_allclose(stds, expected_std, rtol=.05, atol=0)
            assert np.all(stds > records[-2]['std']), records
    mid = patches[2]
    adjacent = [float(np.corrcoef(a.ravel(), b.ravel())[0, 1])
                for a, b in ((mid[1:], mid[:-1]), (mid[:, 1:], mid[:, :-1]))]
    assert max(abs(v) for v in adjacent) < .03, adjacent
    scene.frame_set(2)
    next_frame = _patches(_linear_still(scene, out, 'noise_next_frame')[:, :, 0])
    correlations = [float(np.corrcoef(a.ravel(), b.ravel())[0, 1]) for a, b in zip(patches, next_frame)]
    assert max(abs(v) for v in correlations) < .03, correlations
    scene.frame_set(1)
    scene.wfrl_synth.noise = 0
    return dict(levels=levels.tolist(), samples=records, adjacent_correlation=adjacent,
                next_frame_correlation=correlations)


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
        # The mixed-color patch stays within gamut during extrapolation.
        selected = slice(-1, None) if amount > 1 else slice(None)
        np.testing.assert_allclose(rgb[selected], expected[selected], atol=.001)
        samples[str(amount)] = rgb.tolist()
    scene.wfrl_synth.saturation = 1
    return samples


def _edge_width(rgb):
    h, w = rgb.shape[:2]
    profile = rgb[h // 4:3 * h // 4, w // 2 - 24:w // 2 + 24, 0].mean(axis=0, dtype=np.float64)
    profile = (profile - profile[:5].mean()) / (profile[-5:].mean() - profile[:5].mean())
    assert np.all(np.diff(profile) >= -.002), profile
    low, high = np.interp([.1, .9], profile, np.arange(len(profile)))
    return float(high - low)


def _blur(scene, synth, export, recorder, chart, out):
    _set_colors(chart, [(0, 0, 0)] * 2 + [(1, 1, 1)] * 2)
    scene.view_settings.view_transform = 'Raw'
    scene.render.dither_intensity = 0
    scene.eevee.taa_render_samples = 64
    scene.wfrl_synth.blur_px = 8
    render = scene.render
    bounds = render.bl_rna.properties['filter_size']
    assert render.filter_size == 2.0, render.filter_size
    saved = 3.125
    render.filter_size = saved
    rows = []
    for scale in ('100', '50'):
        path = out / f'edge_{scale}.png'
        filter_sizes = []

        def capture(sc, *args):
            filter_sizes.append(sc.render.filter_size)

        bpy.app.handlers.render_pre.append(capture)
        try:
            ok, output = export.start(bpy.context, scene, str(path), 'PNG', scale)
        finally:
            bpy.app.handlers.render_pre.remove(capture)
        assert ok, output
        width, height = export.EXPORT_SIZES[scale]
        assert filter_sizes == [8 * width / 2688], filter_sizes
        assert render.filter_size == saved, render.filter_size
        pixel_grid = synth.obj(scene, 'Noise').active_material.node_tree.nodes['PixelGrid']
        assert tuple(pixel_grid.inputs[1].default_value)[:2] == (672, 380)
        rgb = _pixels(Path(output) / 'frame_0001.png')
        assert rgb.shape[:2] == (height, width), rgb.shape
        edge = _edge_width(rgb)
        rows.append(dict(width=width, filter_px=filter_sizes[0], edge_px=edge, full_frame_px=edge * 2688 / width))
    assert rows[0]['edge_px'] > 2 and rows[1]['edge_px'] > 1, rows
    assert abs(rows[0]['full_frame_px'] - rows[1]['full_frame_px']) < 1.0, rows
    recorder.start_recording(scene)
    recorder.stop_recording(scene)
    with patch.object(export, '_render', side_effect=RuntimeError('render interrupted')):
        for submit in (export.start, recorder.export_recording):
            ok, message = submit(bpy.context, scene, str(out / 'interrupted.png'), 'PNG', '50')
            assert not ok and 'render interrupted' in message, message
            assert render.filter_size == saved and not export.busy()
    return dict(rna_hard=[bounds.hard_min, bounds.hard_max], rna_soft=[bounds.soft_min, bounds.soft_max],
                preview_width=672, preview_filter_px=2.0, restored_filter_px=render.filter_size, exports=rows,
                restored_after_error=['plain', 'recorded'])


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
            scene = synth.build_scene(672, 380)
            with synth.quiet():
                settings = scene.wfrl_synth
                settings.fps, settings.length_mode, settings.duration_s = 1, 'DURATION', 1
                settings.stamp = False
                settings.noise = settings.vignette = 0
            synth.ensure_backgrounds(settings)
            synth.rebuild_plan(scene)
            synth.apply_look(scene)
            chart = _chart(scene, synth)
            result = dict(vignette=_vignette(scene, chart, out), noise=_noise(scene, chart, out),
                          saturation=_saturation(scene, chart, out),
                          blur=_blur(scene, synth, export, recorder, chart, out))
    finally:
        addon.unregister()
    write_json(out / 'result.json', dict(status='PASS', final=True, **result))
    print('DOWN_SYNTH_LOOK_PASS', flush=True)


if __name__ == '__main__':
    main()
