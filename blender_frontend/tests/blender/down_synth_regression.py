"""T1 Down synthetic view: scene build, per-frame state, presets and a short 2688x1520 export."""
import importlib
import json
import os
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
import _native
MODULE = _native.addon_module()
addon = importlib.import_module(MODULE)
_native.check_addon_root(addon)
synth = importlib.import_module(MODULE + '.down_synth.scene')
export = importlib.import_module(MODULE + '.down_synth.export')
planning = importlib.import_module(MODULE + '.down_synth.plan')
shapes = importlib.import_module(MODULE + '.down_synth.shapes')
OUT = _native.output_directory()
STILLS = os.environ.get('WFRL_SYNTH_STILLS', '1') != '0'

addon.register()
scene = synth.build_scene()
settings = scene.wfrl_synth
synth.generate_ground(scene)
settings.shape_mode = 'SEQUENCE'
settings.sequence = '0, 1, 2>3, 4@0.45/-0.06r10'
settings.passes = 4
plan = synth.rebuild_plan(scene)
assert plan and len(plan['passes']) == 4, scene.get('wfrl_down_synth_error')
assert scene.frame_end == plan['frames']
assert synth.validate(scene) == (True, '')


def blade_bounds():
    blade = synth.obj(scene, 'Blade')
    co = np.empty(len(blade.data.vertices) * 3, np.float32)
    blade.data.vertices.foreach_get('co', co)
    co = co.reshape(-1, 3) + np.asarray(blade.location)
    return co


# The blade tip follows the planned track; hidden between passes.
checked = 0
for frame in range(1, plan['frames'] + 1):
    scene.frame_set(frame)
    state = planning.state_at(plan, planning.frame_time(plan, frame))
    co = blade_bounds()
    aspect = synth.aspect_of(scene)
    if state['visible']:
        tip = co[0]
        _, left, _ = shapes.outline(state['level'])
        assert abs(tip[0] - (state['tip_u'] + left[0] - aspect / 2)) < 1e-4, (frame, tip, state)
        assert abs(tip[1] - (.5 - state['tip_v'])) < 1e-4, (frame, tip, state)
        assert state['tip_v'] >= planning.TRACK_MIN_V - 1e-6
        checked += 1
    else:
        assert co[:, 0].min() > aspect, frame
assert checked > 10

results = dict(frames=plan['frames'], passes=plan['passes'], stills=[])


def still(name, frame):
    scene.frame_set(frame)
    scene.render.image_settings.media_type = 'IMAGE'
    scene.render.image_settings.file_format = 'PNG'
    path = str(OUT / f'{name}.png')
    scene.render.filepath = path
    with bpy.context.temp_override(scene=scene):
        bpy.ops.render.render(write_still=True, scene=scene.name)
    image = bpy.data.images.load(path)
    assert tuple(image.size) == (2688, 1520), tuple(image.size)
    pixels = np.asarray(image.pixels[:], np.float32).reshape(1520, 2688, 4)
    mean = float(pixels[..., :3].mean())
    bpy.data.images.remove(image)
    results['stills'].append(dict(name=name, frame=frame, mean=mean))
    return mean


if STILLS:
    centers = [int(round(entry['t_center'] * plan['fps'])) + 1 for entry in plan['passes']]
    means = {}
    for preset in ('CLEAR', 'RAIN', 'FOG', 'NIGHT', 'SNOW', 'NIGHT_IR'):
        settings.preset = preset
        means[preset] = still(f'still_{preset}', centers[results['stills'].__len__() % len(centers)])
    assert means['NIGHT'] < means['CLEAR'] * .5 and means['FOG'] > means['NIGHT'], means
    settings.preset = 'CLEAR'
    for index, frame in enumerate(centers):
        still(f'pass_{index + 1}', frame)

# Short clip export at the full resolution.
settings.preset = 'RAIN'
settings.sequence = '0>3, 2'
settings.passes = 2
synth.rebuild_plan(scene)
ok, output = export.start(bpy.context, scene, str(OUT / 'clip.mp4'), 'MP4', 100, blocking=True)
assert ok, output
assert os.path.getsize(output) > 10000
meta = json.loads((OUT / 'clip.json').read_text(encoding='utf-8'))
assert meta['resolution'] == [2688, 1520] and len(meta['frames_state']) == meta['frames']
results.update(clip=output, clip_frames=meta['frames'], renderer=meta['renderer'])
(OUT / 'result.json').write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')
addon.unregister()
print('DOWN_SYNTH_PASS', json.dumps(dict(frames=results['frames'], clip_frames=results['clip_frames'], renderer=results['renderer']), ensure_ascii=False), flush=True)
