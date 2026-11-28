"""Linear EEVEE pixel measurements for the Down camera's weather and fill light."""
import math
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
from down_synth_light_regression import OUT, addon, configure, export, recorder, render, synth, write_json


def patch_mean(rgb, xy):
    x, y = (round(value * rgb.shape[0] - .5) for value in xy)
    return float(rgb[y - 3:y + 4, x - 3:x + 4].mean())


def preset(scene, name):
    scene.wfrl_synth.preset = name
    configure(scene, noise=0, vignette=0, blur_px=.5, motion_blur=False, stamp=False)


def fog_series(scene):
    settings = scene.wfrl_synth
    settings.preset = 'NIGHT_FILL'
    aspect = synth.aspect_of(scene)
    center = (settings.fill_x * aspect, settings.fill_y)
    outside = (.09 * aspect, .72)
    levels = (0, .2, .4)
    frames = [render(scene, f'night_fog_{amount}', fog=amount) for amount in levels]
    center_y = [patch_mean(frame, center) for frame in frames]
    outer_y = [patch_mean(frame, outside) for frame in frames]
    assert np.all(np.diff(center_y) > .005), center_y
    ambient = [render(scene, f'ambient_fog_{amount}', fog=amount, fog_light=0) for amount in levels]
    outside_error = max(float(np.max(abs(lit[:, :100] - unlit[:, :100]))) for lit, unlit in zip(frames, ambient))
    assert outside_error < 1e-4, outside_error
    settings.preset = 'CLEAR'
    clear = render(scene, 'clear_fog', fog=.4, fog_light=1)
    fog_mat = synth.obj(scene, 'Fog').active_material
    receiver = next(node for node in fog_mat.node_tree.nodes if node.type == 'GROUP').inputs['Fog']
    receiver.default_value = 0
    try:
        ambient_clear = render(scene, 'clear_ambient_receiver')
    finally:
        receiver.default_value = 1
    clear_error = float(np.max(np.abs(clear - ambient_clear)))
    assert clear_error < 1e-4, clear_error

    with synth.quiet():
        spot = settings.spots.add()
        spot.x, spot.y, spot.size, spot.intensity, spot.halo = .68, .42, (.12, .12), .7, 0
    spot_gain = []
    for near in (0., 1.):
        unlit = render(scene, f'spot_fog_off_{near}', fog_near=near, fog_light=0)
        lit = render(scene, f'spot_fog_on_{near}', fog_light=1)
        spot_gain.append(patch_mean(lit, center) - patch_mean(unlit, center))
        assert abs(patch_mean(lit, outside) - patch_mean(unlit, outside)) < 1e-4
    settings.spots.clear()
    assert min(spot_gain) > .05 and abs(spot_gain[0] - spot_gain[1]) < .001, spot_gain
    return dict(center=center_y, outside=outer_y, outside_error=outside_error,
                clear_max_error=clear_error, spot_far_near=spot_gain)


def rotated_beam(scene):
    preset(scene, 'CLEAR')
    configure(scene, gain=.2, fill_light=True, fill_intensity=.6, fill_x=.52, fill_y=.60,
              fill_width=.52, fill_height=.48, fill_angle_deg=27, fill_softness=.02, shadow_strength=0)
    settings = scene.wfrl_synth
    aspect = synth.aspect_of(scene)
    center = np.array([settings.fill_x * aspect, settings.fill_y])
    radians = math.radians(settings.fill_angle_deg)
    half = center + .25 * settings.fill_width * aspect * np.array([math.cos(radians), math.sin(radians)])
    uniform = render(scene, 'uniform', fill_falloff=0)
    graded = render(scene, 'graded', fill_falloff=.3)
    ambient = render(scene, 'beam_off', fill_light=False)
    results = {}
    for name, xy, expected in (('center', center, 1.), ('half', half, .925)):
        base, flat, dim = (patch_mean(rgb, xy) for rgb in (ambient, uniform, graded))
        assert abs(flat / base - 4) < .015, (name, base, flat)
        ratio = (dim - base) / (flat - base)
        assert abs(ratio - expected) < .006, (name, ratio)
        results[name] = dict(ambient=base, uniform=flat, graded=dim, ratio=ratio)
    return results


def particle_extent(rgb):
    brightness = rgb.mean(axis=2)
    y, x = np.nonzero(brightness > .012)
    assert len(x) >= 4
    xy = np.column_stack([x, y])
    weights = brightness[y, x]
    _, axes = np.linalg.eigh(np.cov(xy.T, aweights=weights))
    return float(np.ptp(xy @ axes[:, -1]) + 1)


def precipitation(scene):
    preset(scene, 'CLEAR')
    configure(scene, weather_seed=3, gain=0, fill_light=True, fill_x=.5, fill_y=.5, fill_angle_deg=0,
              fill_width=3, fill_height=3, fill_falloff=0, fill_intensity=0, blade_light=2,
              weather_light=1, nadir_u=1.55, nadir_v=.85, shadow_strength=0)
    results = {}
    for mode in ('SCREEN', 'NADIR'):
        for kind in ('rain', 'snow'):
            amounts = dict(rain=0, snow=0)
            amounts[kind] = 1 / (synth.RAIN_SLOTS if kind == 'rain' else synth.SNOW_SLOTS)
            shutters = (.25, .5) if kind == 'rain' else (.25, 2.)
            seed = 3 if kind == 'rain' else 5
            sizes = [particle_extent(render(scene, f'{mode}_{kind}_{shutter}', shutter=shutter, weather_seed=seed,
                                            precip_mode=mode, hide=('Blade', 'Tower', 'TowerRim'), **amounts))
                     for shutter in shutters]
            ratio = sizes[1] / sizes[0]
            if kind == 'rain':
                assert 1.75 < ratio < 2.25, (mode, kind, sizes)
            else:
                assert sizes[1] > sizes[0] + 1.5, (mode, kind, sizes)
            results[f'{mode}_{kind}'] = sizes
    configure(scene, precip_mode='SCREEN', snow=0, rain=1 / synth.RAIN_SLOTS, shutter=.5)
    vertices = synth.obj(scene, 'Rain').data.vertices
    length = (vertices[3].co - vertices[0].co).length
    scene.wfrl_synth.fps = 50
    bpy.context.view_layer.update()
    assert scene.frame_current == 1
    assert abs((vertices[3].co - vertices[0].co).length / length - .5) < 1e-5
    scene.wfrl_synth.fps = 25
    return results


def texture_file(name, reverse=False):
    w, h = 1152, 320
    y, x = np.indices((h, w))
    u, v = x / w, y / h
    ripple = .11 * np.sin(2 * np.pi * (x / 6 + y / 11))
    data = np.ones((h, w, 4), dtype=np.float32)
    data[..., 0] = .16 + .65 * u + ripple
    data[..., 1] = .16 + .55 * v + ripple
    data[..., 2] = .22 + .32 * u + .15 * v + ripple
    img = bpy.data.images.new(name, w, h, alpha=False, float_buffer=True)
    img.pixels.foreach_set((data[::-1, ::-1] if reverse else data).ravel())
    img.file_format = 'OPEN_EXR'
    img.filepath_raw = str(OUT / (name + '.exr'))
    img.save()
    path = img.filepath_raw
    bpy.data.images.remove(img)
    return path


def drop_profile(wet, dry):
    difference = np.max(np.abs(wet - dry), axis=2)
    y, x = np.nonzero(difference > .012)
    assert len(x) > 130, len(x)
    center = np.array([x.mean(), y.mean()])
    yy, xx = np.ogrid[:wet.shape[0], :wet.shape[1]]
    r = np.hypot((xx - center[0]) / (np.ptp(x) / 2), (yy - center[1]) / (np.ptp(y) / 2))
    core, outside = r < .58, (r > 1.25) & (r < 1.75)
    inside_rgb, dry_rgb = wet[core].mean(axis=0), dry[core].mean(axis=0)
    np.testing.assert_allclose(inside_rgb, dry_rgb, rtol=.15, atol=0)
    luma = wet @ [.2126, .7152, .0722]
    ref = dry @ [.2126, .7152, .0722]
    wet_std, dry_std, outer_std = (float(p.std()) for p in (luma[core], ref[core], luma[outside]))
    assert wet_std < .55 * min(dry_std, outer_std), (wet_std, dry_std, outer_std)
    means = [float(luma[core].mean()), float(luma[outside].mean())]
    assert abs(means[0] / means[1] - 1) < .15, means
    # Red minus green cancels the fixture's ripple, leaving two independent spatial slopes.
    y, x = np.nonzero(core)
    axes = np.column_stack([x - x.mean(), y - y.mean(), np.ones(len(x))])

    def slopes(rgb):
        return np.linalg.lstsq(axes, rgb[core, 0] - rgb[core, 1], rcond=None)[0][:2]

    magnification = slopes(dry) / slopes(wet)
    assert np.all((magnification > 1.07) & (magnification < 1.25)), magnification
    return dict(center_px=center.tolist(), std_inside=wet_std, std_dry=dry_std, std_outside=outer_std,
                mean_in_out=means, magnification_xy=magnification.tolist(), core_rgb=inside_rgb.tolist())


def lens_drops(scene):
    preset(scene, 'CLEAR')
    settings = scene.wfrl_synth
    item = synth.background_of(settings)
    first = texture_file('texture')
    second = texture_file('reversed_texture', reverse=True)
    with synth.quiet():
        item.kind, item.image_path, item.fit, item.show_tower = 'IMAGE', first, 'COVER', False
    synth.generate_ground(scene)
    scene.frame_set(1)
    hide = ('Blade',)
    dry = render(scene, 'drop_dry', hide=hide, weather_seed=25, lens_drops=0)
    wet = render(scene, 'drop_wet', hide=hide, lens_drops=1 / synth.DROP_SLOTS)
    start = drop_profile(wet, dry)
    scene.frame_set(1 + 2 * scene.render.fps)
    later = drop_profile(render(scene, 'drop_after_2s', hide=hide), dry)
    dx, dy = np.subtract(later['center_px'], start['center_px'])
    assert abs(dx) < 2 and 12 < dy < 36, (dx, dy)
    configure(scene, weather_seed=26)
    scene.frame_set(1)
    repeated = render(scene, 'drop_repeat', hide=hide, weather_seed=25)
    repeat_error = float(np.max(np.abs(wet - repeated)))
    assert repeat_error < 1e-5, repeat_error
    scene.frame_set(51)
    samples = {}

    def trace(sc, *args):
        if sc.as_pointer() in synth._RENDER_FRAMES:
            corners = synth.obj(sc, 'Drops').data.vertices
            samples[sc.frame_current + sc.frame_subframe] = tuple(tuple(corners[i].co) for i in range(4))

    bpy.app.handlers.frame_change_pre.append(trace)
    try:
        render(scene, 'drop_long_exposure', hide=hide, motion_blur=True, shutter=1.5)
    finally:
        bpy.app.handlers.frame_change_pre.remove(trace)
    assert len(samples) > 1 and len(set(samples.values())) == 1, samples
    configure(scene, motion_blur=False, shutter=.5)
    scene.frame_set(1)
    backgrounds = {}
    for label, path, fit in (('stretch', first, 'STRETCH'), ('reversed', second, 'COVER')):
        with synth.quiet():
            item.image_path, item.fit = path, fit
        synth.generate_ground(scene)
        bpy.context.view_layer.update()
        source = synth.obj(scene, 'Ground').active_material.node_tree.nodes
        drops = synth.obj(scene, 'Drops').active_material.node_tree.nodes
        assert drops['DropSample0'].image == source['Image'].image
        mapping = source['BackgroundFit'].inputs
        for index, name in ((1, 'Scale'), (2, 'Location')):
            assert tuple(drops['DropFit'].inputs[index].default_value) == tuple(mapping[name].default_value)
        wet_other = render(scene, label + '_wet', hide=hide)
        dry_other = render(scene, label + '_dry', hide=(*hide, 'Drops'))
        profile = drop_profile(wet_other, dry_other)
        assert np.max(np.abs(np.subtract(profile['core_rgb'], start['core_rgb']))) > .06
        backgrounds[label] = profile['core_rgb']
    return dict(start=start, after_2s=later, dx_px=float(dx), dy_px=float(dy),
                repeat_max_error=repeat_error, exposure_subframes=sorted(samples), background_rgb=backgrounds)


def imaging_fields(scene):
    settings = scene.wfrl_synth
    for key, default, maximum in (('fog_light', 1., 2.), ('fill_falloff', .3, 1.)):
        prop = settings.bl_rna.properties[key]
        assert abs(prop.default - default) < 1e-6 and (prop.hard_min, prop.hard_max) == (0., maximum)
        assert '默认值为假设，待现场画面确认' in prop.description
    configure(scene, fog_light=1.4, fill_falloff=.65, read_noise=.003)
    snapshot = recorder.snapshot_of(settings)
    configure(scene, fog_light=0, fill_falloff=0, read_noise=0)
    synth.apply_settings(settings, snapshot)
    normal = export.sidecar(scene, 'weather.png', 'PNG')['imaging']
    for key, expected in (('fog_light', 1.4), ('fill_falloff', .65), ('read_noise', .003)):
        assert abs(normal[key] - expected) < 1e-6 and normal[key] == snapshot[key]


def main():
    handlers = (bpy.app.handlers.depsgraph_update_pre, bpy.app.handlers.frame_change_post)
    addon.register()
    try:
        assert all(group.count(synth.sync_weather_inputs) == 1 for group in handlers)
        scene = synth.build_scene(672, 380)
        bpy.context.window.scene = scene
        synth.generate_ground(scene)
        synth.rebuild_plan(scene)
        scene.frame_set(1)
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_depth = '32'
        results = dict(fog=fog_series(scene), fill=rotated_beam(scene), exposure_px=precipitation(scene),
                       drops=lens_drops(scene))
        imaging_fields(scene)
    finally:
        addon.unregister()
    assert all(synth.sync_weather_inputs not in group for group in handlers)
    write_json(OUT / 'result.json', dict(status='PASS', final=True, **results))
    print('DOWN_SYNTH_WEATHER_PASS', flush=True)


if __name__ == '__main__':
    main()
