"""Linear EEVEE pixel measurements for the Down camera's weather and fill light."""
import math
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
from down_synth_light_regression import (
    OUT, addon, center_pass, configure, drop_ellipses, export, recorder, render, synth, write_json,
)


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


def drop_cores(scene, shape):
    """Rasterize the inner 35% of each projected mesh ellipse at camera pixel centres."""
    height, width = shape[:2]
    result = {}
    for i, ((cx, cy), radii) in enumerate(drop_ellipses(scene, shape)):
        rx, ry = radii * .35
        if rx < 1 or not (rx <= cx < width - rx and ry <= cy < height - ry):
            continue
        x, y = np.arange(int(cx - rx), int(cx + rx) + 1), np.arange(int(cy - ry), int(cy + ry) + 1)
        inside = ((x[None, :] + .5 - cx) / rx) ** 2 + ((y[:, None] + .5 - cy) / ry) ** 2 < 1
        j, k = np.nonzero(inside)
        result[i] = (y[j], x[k])
    return result


def core_stats(image, cores):
    values = [image[pixels] @ [.2126, .7152, .0722] for pixels in cores.values()]
    residuals = np.concatenate([v - v.mean() for v in values])
    return float(np.concatenate(values).mean()), float(residuals.std())


def drop_pass_exposure(scene):
    """Compare the raw camera-aligned AOVs while the blade moves through a long shutter."""
    tree = scene.compositing_node_group
    output = next(n for n in tree.nodes if n.type == 'GROUP_OUTPUT').inputs['Image']
    original = output.links[0].from_socket
    layers = next(n for n in tree.nodes if n.type == 'R_LAYERS')
    errors = {}
    try:
        for name in (synth.post.DROP_OPTICS, synth.post.DROP_RIM):
            tree.links.new(layers.outputs[name], output)
            still = render(scene, name + '_still', lens_drops=.8, motion_blur=False)
            exposure = render(scene, name + '_exposure', motion_blur=True, shutter=1.5)
            assert np.max(still[..., 0]) > .025
            if name == synth.post.DROP_OPTICS:
                coverage = still[..., 2]
                interior = coverage > .88
                signed_xy = 2 * still[..., :2] - coverage[..., None]
                assert interior.sum() > 2000 and np.all(signed_xy[interior].min(axis=0) < -.4)
                assert np.all(signed_xy[interior].max(axis=0) > .4)
            error = float(np.max(abs(still - exposure)))
            assert error < .01, (name, error)
            errors[name] = error
    finally:
        tree.links.new(original, output)
    return errors


def drop_sync_ids(scene):
    configure(scene, lens_drops=.8, rain=.05)
    before = {item.session_uid for item in bpy.data.user_map()}
    shutter = scene.render.motion_blur_shutter
    try:
        scene.render.motion_blur_shutter = .71
        synth.sync_weather_inputs(scene)
        assert scene['_wfrl_precip_exposure'] == synth._weather_exposure(scene)
        assert {item.session_uid for item in bpy.data.user_map()} == before
    finally:
        scene.render.motion_blur_shutter = shutter
    return len(before)


def subject_drop_stats(dry, wet, background, pixels):
    dry_luma, wet_luma, background_luma = (image[pixels] @ [.2126, .7152, .0722] for image in (dry, wet, background))
    dry_mean, wet_mean, ground_mean = (float(luma.mean()) for luma in (dry_luma, wet_luma, background_luma))
    assert abs(wet_mean / dry_mean - 1) < .10, (dry_mean, wet_mean)
    assert abs(wet_mean - ground_mean) > .75 * abs(dry_mean - ground_mean) > .025, (dry_mean, wet_mean, ground_mean)
    dry_std, wet_std = float(dry_luma.std()), float(wet_luma.std())
    assert wet_std < .80 * dry_std, (dry_std, wet_std)
    return dict(pixels=len(dry_luma), dry_mean=dry_mean, wet_mean=wet_mean, ground_mean=ground_mean,
                dry_std=dry_std, wet_std=wet_std)


def rolling_blade_drop(scene):
    blade, shadow = (synth.obj(scene, name) for name in ('Blade', 'Shadow'))
    mesh, paint, shade = blade.data, blade.active_material, shadow.active_material
    vertices_before = len(mesh.vertices)
    # At the centre pass, slot 23 of seed 42 straddles the blade edge during a 20 ms readout.
    wet = render(scene, 'rolling_blade_wet', rolling_shutter_ms=20, weather_seed=42, lens_drops=.8,
                 motion_blur=False, rain=0)
    pixels = drop_cores(scene, wet.shape)[23]
    assert blade.data == shadow.data == mesh and len(mesh.vertices) != vertices_before
    assert blade.active_material == paint and shadow.active_material == shade and paint != shade
    field = paint.node_tree.nodes['Drop field']
    assert field.node_tree == synth.obj(scene, 'Drops').active_material.node_tree.nodes['Drop field'].node_tree
    for output, aov in (('Optics', synth.post.DROP_OPTICS), ('Rim', synth.post.DROP_RIM)):
        assert any(link.to_node.type == 'OUTPUT_AOV' and link.to_node.aov_name == aov
                   for link in field.outputs[output].links)

    dry = render(scene, 'rolling_blade_dry', lens_drops=0)
    hidden = render(scene, 'rolling_blade_hidden', hide=('Blade', 'Shadow'))
    return dict(readout_ms=20, seed=42, slot=23, **subject_drop_stats(dry, wet, hidden, pixels))


def scene_behind_drops(scene):
    scene.wfrl_synth.preset = 'HEAVY_RAIN'
    scene.frame_set(1)
    results = {}
    for fog in (0., .32):
        wet = render(scene, f'heavy_wet_{fog}', weather_seed=1, rain=0, noise=0, vignette=0, stamp=False,
                     lens_drops=.8, fog=fog)
        cores = drop_cores(scene, wet.shape)
        dry = render(scene, f'heavy_dry_{fog}', lens_drops=0)
        baseline, dry_std = core_stats(dry, cores)
        mean, std = core_stats(wet, cores)
        assert len(cores) >= 20 and abs(mean / baseline - 1) < .05, (fog, baseline, mean)
        assert std < .80 * dry_std, (fog, dry_std, std)
        rgb_means = [np.concatenate([image[p] for p in cores.values()]).mean(axis=0) for image in (dry, wet)]
        np.testing.assert_allclose(rgb_means[1], rgb_means[0], rtol=.05, atol=0)
        results[str(fog)] = dict(drops=len(cores), pixels=sum(len(y) for y, _ in cores.values()),
                                 dry_mean=baseline, wet_mean=mean, dry_local_std=dry_std, wet_local_std=std,
                                 dry_rgb=rgb_means[0].tolist(), wet_rgb=rgb_means[1].tolist())

    for kind in ('rain', 'snow'):
        amounts = dict(rain=0, snow=0)
        amounts[kind] = 1
        particles_dry = render(scene, kind + '_through_dry_lens', lens_drops=0, **amounts)
        particles_wet = render(scene, kind + '_through_wet_lens', lens_drops=.8)
        dry_signal, wet_signal = particles_dry - dry, particles_wet - wet
        hit = {i: p for i, p in cores.items() if (dry_signal[p] @ [.2126, .7152, .0722]).max() > .015}
        assert len(hit) >= 2, (kind, len(hit))
        dry_gain, wet_gain = (core_stats(signal, hit)[0] for signal in (dry_signal, wet_signal))
        assert dry_gain > .001 and .50 < wet_gain / dry_gain < 1.5, (kind, dry_gain, wet_gain)
        results[kind] = dict(drops=len(hit), dry_signal=dry_gain, wet_signal=wet_gain)
    configure(scene, rain=0, snow=0)
    state = center_pass(scene, 0)
    # Seed 4 places one drop across the blade edge and one on the textured tower wall.
    wet = render(scene, 'subjects_wet', lens_drops=.8, weather_seed=4, blade_gain=1.5, motion_blur=False)
    cores = drop_cores(scene, wet.shape)
    dry = render(scene, 'subjects_dry', lens_drops=0)
    ground = render(scene, 'subjects_ground', hide=('Blade', 'Shadow', 'Tower', 'TowerRim'))
    left, right, rows = synth.geometry.blade_outline(state, synth.aspect_of(scene))
    for name, index in (('blade', 25), ('tower', 9)):
        pixels = cores[index]
        y, x = ((p + .5) / wet.shape[0] for p in pixels)
        if name == 'blade':
            inside = (y >= rows.min()) & (x > np.interp(y, rows, left)) & (x < np.interp(y, rows, right))
            assert .4 < inside.mean() < .8, inside.mean()
        else:
            assert np.all((x > synth.TOWER_LEFT_U + synth.TOWER_CORNER_R) &
                          (y < synth.tower_bottom_v(x, synth.aspect_of(scene))))
        results[name] = dict(slot=index, **subject_drop_stats(dry, wet, ground, pixels))
    results['aov_exposure_max_error'] = drop_pass_exposure(scene)
    results['ids_during_shutter_sync'] = drop_sync_ids(scene)
    results['rolling_blade'] = rolling_blade_drop(scene)
    configure(scene, rolling_shutter_ms=0)
    return results


def lens_drops(scene):
    full_scene = scene_behind_drops(scene)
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
    scene.frame_set(1)
    other = render(scene, 'drop_other_seed', hide=hide, weather_seed=42)
    y, x = np.nonzero(np.max(abs(other - dry), axis=2) > .012)
    assert len(x) > 130
    other_center = [float(x.mean()), float(y.mean())]
    assert np.max(abs(wet[y, x] - dry[y, x])) <= .012, (start['center_px'], other_center)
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
        exposed = render(scene, 'drop_long_exposure', hide=hide, motion_blur=True, shutter=1.5)
    finally:
        bpy.app.handlers.frame_change_pre.remove(trace)
    assert len(samples) > 1 and len(set(samples.values())) == 1, samples
    frozen = render(scene, 'drop_frozen', hide=hide, motion_blur=False, shutter=.5)
    cores = drop_cores(scene, frozen.shape)
    exposure_error = float(np.max(abs(exposed - frozen)))
    assert cores and exposure_error < .004, exposure_error
    scene.frame_set(1)
    backgrounds = {}
    for label, path, fit in (('stretch', first, 'STRETCH'), ('reversed', second, 'COVER')):
        with synth.quiet():
            item.image_path, item.fit = path, fit
        synth.generate_ground(scene)
        bpy.context.view_layer.update()
        wet_other = render(scene, label + '_wet', hide=hide, lens_drops=1 / synth.DROP_SLOTS)
        dry_other = render(scene, label + '_dry', hide=(*hide, 'Drops'))
        profile = drop_profile(wet_other, dry_other)
        assert np.max(np.abs(np.subtract(profile['core_rgb'], start['core_rgb']))) > .06
        backgrounds[label] = profile['core_rgb']
    return dict(start=start, after_2s=later, dx_px=float(dx), dy_px=float(dy),
                other_seed_center_px=other_center, repeat_max_error=repeat_error,
                exposure_subframes=sorted(samples), exposure_max_error=exposure_error,
                background_rgb=backgrounds, scene=full_scene)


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
