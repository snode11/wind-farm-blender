"""Paired EEVEE renders of the Down camera's fill, near fog, weather and infrared response."""
import importlib
import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
import _native

MODULE = _native.addon_module()
addon = importlib.import_module(MODULE)
_native.check_addon_root(addon)
synth = importlib.import_module(MODULE + '.down_synth.scene')
recorder = importlib.import_module(MODULE + '.down_synth.recorder')
export = importlib.import_module(MODULE + '.down_synth.export')
write_json = importlib.import_module(MODULE + '.atomic_json').write_json
OUT = _native.output_directory()


def configure(scene, **values):
    with synth.quiet():
        for key, value in values.items():
            setattr(scene.wfrl_synth, key, value)
    synth.apply_look(scene)


def center_pass(scene, level):
    with synth.quiet():
        settings = scene.wfrl_synth
        settings.shape_mode, settings.level, settings.passes = 'FIXED', level, 1
        settings.track_y, settings.tip_sway = .35, 0
    plan = synth.rebuild_plan(scene)
    frame = 1 + round(plan['passes'][0]['t_center'] * plan['fps'])
    scene.frame_set(frame)
    return synth.planning.state_at(plan, synth.planning.frame_time(plan, frame))


def render(scene, name, *, hide=(), **values):
    configure(scene, **values)
    objects = [synth.obj(scene, key) for key in hide]
    visibility = [item.hide_render for item in objects]
    path = OUT / (name + '.exr')
    scene.render.filepath = str(path)
    try:
        for item in objects:
            item.hide_render = True
        with bpy.context.temp_override(scene=scene):
            assert bpy.ops.render.render(write_still=True, scene=scene.name) == {'FINISHED'}
    finally:
        for item, hidden in zip(objects, visibility):
            item.hide_render = hidden
    image = bpy.data.images.load(str(path))
    try:
        width, height = image.size
        pixels = np.empty((height, width, 4), np.float32)
        image.pixels.foreach_get(pixels.ravel())
        return pixels[::-1, :, :3]
    finally:
        bpy.data.images.remove(image)


def patch_at(pixels, point):
    x, y = (int(value * pixels.shape[0]) for value in point)
    return pixels[y - 2:y + 3, x - 2:x + 3]


def light_pixels(scene, tip):
    u = tip['tip_u']
    beam = u + .16
    points = dict(blade_in=(beam, .74), blade_out=(u - .22, .74), tower_in=(beam, .10),
                  tower_out=(1.65, .10), ground_in=(beam, .27), ground_out=(u - .22, .27))
    dark = render(scene, 'lamp_off', gain=.22, blade_gain=.22, fill_light=False, fill_x=beam / synth.aspect_of(scene),
                  fill_y=.5, fill_height=1.45, fill_width=.17, fill_angle_deg=0, fill_softness=.025,
                  blade_light=1.5, tower_light=.8, shadow_offset=(0, -.35), shadow_strength=0)
    near_only = render(scene, 'near_fill', fill_light=True, fill_intensity=0)
    lit = render(scene, 'ground_fill', fill_intensity=.55)
    shaded = render(scene, 'fill_shadow', shadow_strength=1)
    values = {k: [float(patch_at(frame, xy).mean()) for frame in (dark, near_only, lit, shaded)]
              for k, xy in points.items()}
    for key in ('blade_in', 'tower_in'):
        base, near, full, _ = values[key]
        assert near > 3 * base and abs(full - near) < .002, (key, values)
    for key in ('blade_out', 'tower_out', 'ground_out'):
        assert np.ptp(values[key]) < .002, (key, values)
    base, near, full, shadow = values['ground_in']
    assert abs(near - base) < .002 and full > 3 * base and abs(shadow - base) < .003, values
    xy = points['ground_in']
    fog_shadow = patch_at(render(scene, 'fog_on_shadow', fog=.72, fog_near=.5, fog_light=0, fog_color=(.95,) * 3), xy)
    fog_lit = patch_at(render(scene, 'fog_on_lit_ground', shadow_strength=0), xy)
    ground = patch_at(lit, xy)
    fog_color = .95 * scene.wfrl_synth.gain
    fog_alpha = (fog_lit - ground) / (fog_color - ground)
    ground_shadow = patch_at(shaded, xy)
    np.testing.assert_allclose(fog_shadow, ground_shadow + fog_alpha * (fog_color - ground_shadow),
                               rtol=0, atol=.003)

    with synth.quiet():
        spot = scene.wfrl_synth.spots.add()
        spot.x, spot.y, spot.intensity, spot.halo = beam / synth.aspect_of(scene), xy[1], .6, 0
    spot_shadow = patch_at(render(scene, 'shadow_in_spot', fog=0, shadow_strength=1), xy)
    spot_only = patch_at(render(scene, 'spot_only', fill_light=False), xy)
    np.testing.assert_allclose(spot_shadow, spot_only, rtol=0, atol=.003)
    with synth.quiet():
        spot.halo = .5
    halo = patch_at(render(scene, 'halo_clear'), xy)
    fog_halo = patch_at(render(scene, 'halo_over_fog', fog=.72), xy)
    with synth.quiet():
        spot.halo = 0
    fog_only = patch_at(render(scene, 'fog_without_halo'), xy)
    halo_color = np.asarray(synth._linear((245, 246, 248))[:3])
    halo_alpha = (halo - spot_only) / (halo_color - spot_only)
    assert .45 < halo_alpha.mean() < .55
    np.testing.assert_allclose(fog_halo, fog_only + halo_alpha * (halo_color - fog_only), rtol=0, atol=.003)
    scene.wfrl_synth.spots.clear()
    return values


def fog_pixels(scene, tip):
    points = dict(blade=(tip['tip_u'], .74), tower=(1.30, .10), ground=(.45, .27))
    clear = render(scene, 'fog_off', fog=0, fog_color=(.95,) * 3, fill_light=False, gain=1, blade_gain=.35)
    far = render(scene, 'fog_far', fog=.72, fog_near=0)
    half = render(scene, 'fog_half', fog_near=.5)
    full = render(scene, 'fog_full', fog_near=1)
    hide = ('Blade', 'Tower', 'TowerRim')
    ground = render(scene, 'fog_ground_off', hide=hide, fog=0)
    ground_full = render(scene, 'fog_ground_full', hide=hide, fog=.72)
    values = {}
    for key, xy in points.items():
        b, f0, f5, f1, g, g1 = (patch_at(frame, xy) for frame in (clear, far, half, full, ground, ground_full))
        # Removing the near geometry measures the full ground veil at the very same pixels.
        alpha = (g1 - g) / (.95 - g)
        assert .33 < alpha.mean() < .82, (key, alpha)
        np.testing.assert_allclose(f1, b + alpha * (.95 - b), rtol=0, atol=.004)
        if key == 'ground':
            np.testing.assert_allclose(f0, f1, rtol=0, atol=.003)
            np.testing.assert_allclose(f5, f1, rtol=0, atol=.003)
        else:
            np.testing.assert_allclose(f0, b, rtol=0, atol=.002)
            np.testing.assert_allclose(f5, (b + f1) / 2, rtol=0, atol=.004)
        values[key] = dict(clear=float(b.mean()), near0=float(f0.mean()), near05=float(f5.mean()),
                           near1=float(f1.mean()), ground_alpha=float(alpha.mean()))
    return values


def infrared_pixels(scene):
    state = center_pass(scene, 4)
    left, right, rows = synth.geometry.blade_outline(state, synth.aspect_of(scene))
    ends = [0, *synth.shapes.tip_bands()[4]]

    def bands(image):
        height = image.shape[0]
        rgb = []
        for start, stop in zip(ends, ends[1:]):
            y = np.arange(height)
            depth = (y + .5) / height - state['tip_v']
            y = y[(depth > start + .3 * (stop - start)) & (depth < stop - .3 * (stop - start))]
            mid = np.interp((y + .5) / height, rows, (left + right) / 2)
            rgb.append(np.median(image[y, (mid * height).astype(int)], axis=0))
        return np.asarray(rgb)

    visible = bands(render(scene, 'visible_bands', ir_mode=False, fog=0, saturation=1, blade_gain=.7))
    assert np.all(visible[[0, 2], 0] > 5 * visible[[0, 2], 1]), visible
    result = {}
    for level in (.85, 1.2):
        colors = bands(render(scene, 'ir_' + str(level), ir_mode=True, ir_red_level=level))
        white_y = colors[1] @ [.2126, .7152, .0722]
        red = colors[[0, 2]]
        np.testing.assert_allclose(red.max(axis=1), red.min(axis=1), rtol=0, atol=.004)
        ratios = red.mean(axis=1) / white_y
        np.testing.assert_allclose(ratios, level, rtol=0, atol=.018)
        result[str(level)] = ratios.tolist()
    return result


def drop_ellipses(scene, shape):
    """Projected centres and radii in output pixels, with the same slot order as the drop mesh."""
    height, width = shape[:2]
    scale = width / synth.aspect_of(scene)
    mesh = synth.obj(scene, 'Drops').data
    xyz = np.empty((len(mesh.vertices), 3), np.float32)
    mesh.vertices.foreach_get('co', xyz.ravel())
    xy = xyz.reshape(-1, 4, 3)[:, :, :2] * (scale, -scale) + (width / 2, height / 2)
    return zip(xy.mean(axis=1), np.ptp(xy, axis=1) / 2)


def weather_pixels(scene):
    scene.frame_set(1)
    scene.wfrl_synth.preset = 'NIGHT_FILL'
    with synth.quiet():
        spot = scene.wfrl_synth.spots.add()
        spot.x, spot.y, spot.size, spot.angle_deg = .76, .52, (.32, .29), 0
        spot.core, spot.intensity, spot.halo = .85, 1.1, 0
    background = render(scene, 'weather_background', noise=0, vignette=0, motion_blur=False, blur_px=.5,
                        fill_x=.24, fill_y=.5, fill_width=.35, fill_height=.73, fill_softness=.025,
                        fill_angle_deg=0, fill_intensity=.18, blade_light=1.7, shadow_strength=0)
    h, w = background.shape[:2]
    y, x = np.ogrid[:h, :w]
    regions = {'fill': (abs(x / w - .24) < .125) & (abs(y / h - .50) < .25),
               'spot': ((x / w - .76) * w / h / .22) ** 2 + ((y / h - .52) / .20) ** 2 < 1}
    outside = (abs(x / w - .50) < .035) & (abs(y / h - .5) < .3)
    result = {}
    for kind in ('rain', 'snow', 'lens_drops'):
        amounts = dict(rain=0, snow=0, lens_drops=0)
        amounts[kind] = 1
        ambient = render(scene, kind + '_ambient', weather_light=0, **amounts)
        lit = render(scene, kind + '_lit', weather_light=1)
        delta = (lit - ambient).mean(axis=2)
        assert abs(delta[outside]).max() < .002, (kind, delta[outside].max())
        result[kind] = {}
        if kind == 'lens_drops':
            radius2 = np.full((h, w), np.inf)
            for (cx, cy), (rx, ry) in drop_ellipses(scene, delta.shape):
                if rx > 0 and ry > 0:
                    np.minimum(radius2, ((x + .5 - cx) / rx) ** 2 + ((y + .5 - cy) / ry) ** 2, out=radius2)
            rim = (radius2 > .55 ** 2) & (radius2 < 1.10 ** 2)
            core_delta = float(np.max(abs(delta[radius2 < .35 ** 2])))
            assert core_delta < .002, core_delta
            result[kind]['core_max_delta'] = core_delta
        for name, region in regions.items():
            bright = region & (delta > .04) & ((lit - background).mean(axis=2) > .03)
            if kind == 'lens_drops':
                bright &= rim
            assert bright.sum() >= 30, (kind, name, bright.sum(), delta[region].max())
            result[kind][name] = dict(count=int(bright.sum()), background=float(background[bright].mean()),
                                      lit=float(lit[bright].mean()))
    scene.wfrl_synth.spots.clear()
    return result


def streak_components(mask):
    """Eight-connected illuminated pixels, in top-left-origin image coordinates."""
    remaining = set(zip(*np.nonzero(mask)[::-1]))
    while remaining:
        stack = [remaining.pop()]
        component = []
        while stack:
            x, y = stack.pop()
            component.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbor = (x + dx, y + dy)
                    if neighbor in remaining:
                        remaining.remove(neighbor)
                        stack.append(neighbor)
        if len(component) >= 18:
            yield np.asarray(component, dtype=float) + .5


def nadir_pixels(scene):
    hide = ('Blade', 'Tower', 'TowerRim')
    image = render(scene, 'nadir_rain', precip_mode='NADIR', rain=30 / synth.RAIN_SLOTS, snow=0, lens_drops=0,
                   fill_x=.5, fill_y=.5, fill_width=3, fill_height=3, fill_intensity=0, gain=0, blade_gain=0,
                   hide=hide)
    h, w = image.shape[:2]
    point = np.array((scene.wfrl_synth.nadir_u, scene.wfrl_synth.nadir_v)) * h
    errors = []
    for xy in streak_components(image.mean(axis=2) > .015):
        if (xy.min(axis=0) < 2).any() or (xy.max(axis=0) > (w - 2, h - 2)).any():
            continue
        variance, axes = np.linalg.eigh(np.cov(xy.T))
        if variance[1] > 45 and variance[0] < 1.7:
            errors.append(float(abs((point - xy.mean(axis=0)) @ axes[:, 0])))
    assert len(errors) >= 6 and max(errors) < 8, errors
    motion = {}
    for kind, count, last_frame in (('rain', synth.RAIN_SLOTS, 5), ('snow', synth.SNOW_SLOTS, 18)):
        amounts = dict(rain=0, snow=0)
        amounts[kind] = 1 / count
        sizes, distances, centers = [], [], []
        for frame in (1, last_frame):
            scene.frame_set(frame)
            grey = render(scene, f'nadir_{kind}_{frame}', hide=hide, **amounts).mean(axis=2)
            y, x = np.nonzero(grey > .008)
            weights = grey[y, x]
            xy = np.column_stack((x, y)) + .5
            center = np.average(xy, axis=0, weights=weights)
            centers.append(center)
            distance = np.linalg.norm(center - point)
            distances.append(float(distance))
            radial = (xy - center) @ ((center - point) / distance)
            sizes.append(float(np.sqrt(np.average(radial ** 2, weights=weights))))
        axis = (centers[0] - point) / distances[0]
        normal = np.array((-axis[1], axis[0]))
        assert abs((centers[1] - centers[0]) @ normal) < 1.5, centers
        assert distances[1] < distances[0] - 5 and sizes[1] < sizes[0] * .97, (kind, distances, sizes)
        motion[kind] = dict(distance_px=distances, radial_rms_px=sizes)
    return dict(streaks=len(errors), median_px=float(np.median(errors)), max_px=max(errors), motion=motion)


def preset_pixels(scene):
    settings = scene.wfrl_synth
    scene.frame_set(1)
    spot = settings.spots.add()
    settings.preset = 'NIGHT_IR'
    assert spot.enabled and settings.ir_mode
    samples = {}
    xy = (.45, .27)
    for preset in ('FOG', 'DUST', 'SNOW'):
        with synth.quiet():
            settings.fog_color, settings.rain_angle_deg, spot.enabled = (1, 0, 1), -30, True
        settings.preset = preset
        assert not spot.enabled and not settings.ir_mode and settings.rain_angle_deg == 12
        image = render(scene, 'preset_' + preset, fog=.72, fog_near=.5, gain=1, saturation=1, contrast=0,
                       tint=(1, 1, 1), snow=0, rain=0, lens_drops=0, noise=0, vignette=0, motion_blur=False,
                       blur_px=.5)
        samples[preset] = patch_at(image, xy).mean(axis=(0, 1))
    clear = patch_at(render(scene, 'preset_clear_air', fog=0), xy).mean(axis=(0, 1))
    alpha = (samples['FOG'] - clear) / (.52 - clear)
    for preset, color in (('DUST', (.62, .47, .29)), ('SNOW', (.78, .82, .88))):
        np.testing.assert_allclose(samples[preset], clear + alpha * (color - clear), rtol=0, atol=.004)
    return {key: rgb.tolist() for key, rgb in samples.items()}


def imaging_snapshot(scene):
    settings = scene.wfrl_synth
    values = dict(fog_near=.34, weather_light=1.5, ir_mode=True, ir_red_level=1.1,
                  precip_mode='NADIR', nadir_u=-.23, nadir_v=1.4)
    saved = recorder.snapshot_of(settings)
    configure(scene, **values)
    snapshot = json.loads(json.dumps(recorder.snapshot_of(settings)))
    synth.apply_settings(settings, saved)
    synth.apply_settings(settings, snapshot)
    imaging = export.sidecar(scene, 'probe.png', 'PNG')['imaging']
    for name, value in values.items():
        assert imaging[name] == snapshot[name] == getattr(settings, name)
        if isinstance(value, float):
            assert abs(imaging[name] - value) < 1e-6
        else:
            assert imaging[name] == value
    return {name: imaging[name] for name in values}


def appended_scene_lighting(scene):
    def bindings(owner):
        tree = synth.obj(owner, 'Blade').active_material.node_tree
        emission = next(node for node in tree.nodes if node.type == 'EMISSION')
        look = emission.inputs['Color'].links[0].from_node.node_tree
        lights = look.nodes['Lights'].node_tree
        assert synth.obj(owner, 'Shadow').active_material.node_tree.nodes['Lights'].node_tree == lights
        return look, lights

    def values(look, lights):
        return [look.nodes['BladeGain'].outputs[0].default_value, look.nodes['BladeFill'].outputs[0].default_value,
                lights.nodes['Fill_Amount'].outputs[0].default_value]

    configure(scene, blade_gain=.8, fill_light=True, blade_light=.25, fill_intensity=.5)
    library = str(OUT / 'append-lighting.blend')
    bpy.data.libraries.write(library, {scene})
    with bpy.data.libraries.load(library, link=False) as (_, loaded):
        loaded.scenes = [scene.name]
    appended = loaded.scenes[0]
    assert synth.validate(scene)[0] and synth.validate(appended)[0]
    original, local = bindings(scene), bindings(appended)
    assert all(a != b for a, b in zip(original, local))
    appended.wfrl_synth.blade_gain = 1.75
    with synth.quiet():
        appended.wfrl_synth.blade_light, appended.wfrl_synth.fill_intensity = 1.25, .875
    synth.apply_lights(appended)
    np.testing.assert_allclose(values(*original), [.8, .25, .5])
    np.testing.assert_allclose(values(*local), [1.75, 1.25, .875])
    configure(scene, blade_gain=.625, blade_light=.75, fill_intensity=.125)
    np.testing.assert_allclose(values(*original), [.625, .75, .125])
    np.testing.assert_allclose(values(*local), [1.75, 1.25, .875])
    return dict(original=values(*original), appended=values(*local))


def main():
    addon.register()
    try:
        scene = synth.build_scene(768, 432)
        bpy.context.window.scene = scene
        defaults = scene.wfrl_synth
        assert defaults.precip_mode == 'SCREEN' and not defaults.ir_mode
        np.testing.assert_allclose([defaults.fog_near, defaults.weather_light, defaults.ir_red_level,
                                    defaults.nadir_u, defaults.nadir_v], [.5, 1, .85, 1.34, .21])
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_depth = '32'
        with patch.object(synth, 'GROUND_HEIGHT', 96):
            synth.generate_ground(scene)
            state = center_pass(scene, 0)
            configure(scene, noise=0, vignette=0, motion_blur=False, stamp=False, blur_px=.5)
            results = dict(fill=light_pixels(scene, state), fog=fog_pixels(scene, state),
                           ir_red_white=infrared_pixels(scene))
            # Sample the narrow illuminated drop rims with the camera's 1.5 px AA footprint.
            weather_size = (1344, 756)
            scene.render.resolution_x, scene.render.resolution_y = weather_size
            results.update(weather=weather_pixels(scene), weather_resolution=weather_size)
            scene.render.resolution_x, scene.render.resolution_y = 768, 432
            results.update(nadir=nadir_pixels(scene), preset_fog=preset_pixels(scene), imaging=imaging_snapshot(scene))
            results['appended_scene_lighting'] = appended_scene_lighting(scene)
    finally:
        addon.unregister()
    write_json(OUT / 'result.json', dict(status='PASS', final=True, resolution=[768, 432], **results))
    print('DOWN_SYNTH_LIGHT_PASS', flush=True)


if __name__ == '__main__':
    main()
