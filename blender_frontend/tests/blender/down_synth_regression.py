"""T1 Down synthetic view: scene build, per-frame state, presets, lights and short 2688x1520 / 1280x720 exports."""
import importlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import bpy
from bpy_extras.object_utils import world_to_camera_view
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent))
import _native
MODULE = _native.addon_module()
addon = importlib.import_module(MODULE)
_native.check_addon_root(addon)
synth = importlib.import_module(MODULE + '.down_synth.scene')
export = importlib.import_module(MODULE + '.down_synth.export')
recorder = importlib.import_module(MODULE + '.down_synth.recorder')
planning = importlib.import_module(MODULE + '.down_synth.plan')
shapes = importlib.import_module(MODULE + '.down_synth.shapes')
OUT = _native.output_directory()
STILLS = os.environ.get('WFRL_SYNTH_STILLS', '1') != '0'

addon.register()
scene = synth.build_scene()
settings = scene.wfrl_synth
synth.ensure_backgrounds(settings)
synth.generate_ground(scene)
settings.shape_mode = 'SEQUENCE'
settings.sequence = '0, 1, 3, 4@0.45/-0.06r10'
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
        assert state['level'] == plan['passes'][state['pass_index']]['level'], (frame, state)
        assert abs(tip[0] - (state['tip_u'] + left[0] + state['tip_sway'] - aspect / 2)) < 1e-4, (frame, tip, state)
        assert abs(tip[1] - (.5 - state['tip_v'])) < 1e-4, (frame, tip, state)
        assert state['tip_v'] >= planning.TRACK_MIN_V - 1e-6
        checked += 1
    else:
        assert co[:, 0].min() > aspect, frame
assert checked > 10

# Tip climb: the blade leaves the straight track only near the vertical centre line.
settings.climb, settings.climb_direction, settings.climb_shape = True, 'UP', 'STEP'
climbed = synth.rebuild_plan(scene)
entry = climbed['passes'][0]
assert -40 / 1520 - 1e-6 <= entry['climb'] <= -10 / 1520 + 1e-6, entry
frame = int(round(entry['t_center'] * climbed['fps'])) + 1
scene.frame_set(frame)
state = planning.state_at(climbed, planning.frame_time(climbed, frame))
assert abs(state['climb'] - entry['climb']) < 1e-9, state
assert abs(blade_bounds()[0][1] - (.5 - state['tip_v'])) < 1e-4
assert abs(state['tip_v'] - planning.track_v(entry, state['tip_u'], climbed['aspect']) - entry['climb']) < 1e-9
settings.climb = False
plan = synth.rebuild_plan(scene)

results = dict(frames=plan['frames'], passes=plan['passes'], stills=[])


def still(name, frame):
    synth.apply_look(scene)
    scene.frame_set(frame)
    scene.render.image_settings.media_type = 'IMAGE'
    scene.render.image_settings.file_format = 'PNG'
    path = str(OUT / f'{name}.png')
    scene.render.filepath = path
    with bpy.context.temp_override(scene=scene):
        bpy.ops.render.render(write_still=True, scene=scene.name)
    image = bpy.data.images.load(path)
    assert tuple(image.size) == (2688, 1520), tuple(image.size)
    pixels = np.asarray(image.pixels[:], np.float32).reshape(1520, 2688, 4)[::-1, :, :3]
    mean = float(pixels.mean())
    bpy.data.images.remove(image)
    results['stills'].append(dict(name=name, frame=frame, mean=mean))
    return mean, pixels


def mean_at(pixels, u, v, radius=.02):
    """Mean output value in a square around frame coordinates (u, v) in frame heights."""
    x, y, r = int(u * 1520), int(v * 1520), int(radius * 1520)
    return float(pixels[y - r:y + r, x - r:x + r].mean())


if STILLS:
    centers = [int(round(entry['t_center'] * plan['fps'])) + 1 for entry in plan['passes']]
    means = {}
    for preset in ('CLEAR', 'RAIN', 'FOG', 'NIGHT', 'SNOW', 'NIGHT_IR'):
        settings.preset = preset
        means[preset] = still(f'still_{preset}', centers[results['stills'].__len__() % len(centers)])[0]
    assert means['NIGHT'] < means['CLEAR'] * .5 and means['FOG'] > means['NIGHT'], means
    settings.preset = 'CLEAR'
    for index, frame in enumerate(centers):
        still(f'pass_{index + 1}', frame)

    # Night with the rectangular fill light: lit ground inside the rectangle, dark outside, bright blade.
    settings.preset = 'NIGHT_FILL'
    assert settings.fill_light and synth.light_state(settings)['shadow']
    frame = centers[1]
    state = planning.state_at(plan, planning.frame_time(plan, frame))
    _, pixels = still('still_NIGHT_FILL', frame)
    aspect = synth.aspect_of(scene)
    inside = mean_at(pixels, settings.fill_x * aspect, settings.fill_y - .2)
    outside = mean_at(pixels, .1, .9)
    blade = mean_at(pixels, state['tip_u'] + .02, state['tip_v'] + .10, .005)
    assert inside > 2.5 * outside and blade > inside, (inside, outside, blade)
    results['night_fill'] = dict(inside=inside, outside=outside, blade=blade)

    # A local strong light brightens its spot well above the surrounding night ground.
    settings.preset = 'NIGHT'
    spot = settings.spots.add()
    spot.x, spot.y, spot.size, spot.intensity = .25, .3, (.05, .03), 4.0
    _, pixels = still('still_SPOT', frame)
    lit, dark = mean_at(pixels, .25 * aspect, .3, .01), mean_at(pixels, .25 * aspect, .55, .01)
    assert lit > 3 * dark, (lit, dark)
    results['spot'] = dict(lit=lit, dark=dark)
    settings.spots.clear()

# Short clip export at the full resolution.
settings.preset = 'RAIN'
settings.sequence = '0, 3'
settings.passes = 2
synth.rebuild_plan(scene)
ok, output = export.start(bpy.context, scene, str(OUT / 'clip.mp4'), 'MP4', '100')
assert ok, output
assert os.path.getsize(output) > 10000
meta = json.loads((OUT / 'clip.json').read_text(encoding='utf-8'))
assert meta['resolution'] == [2688, 1520] and len(meta['frames_state']) == meta['frames']
results.update(clip=output, clip_frames=meta['frames'], renderer=meta['renderer'])

# 1280x720 keeps the frame layout and the schedule; the render size is restored afterwards.
frames_before = scene.frame_end
settings.motion_blur = False
rendered_tips = {}


def capture_rendered_tip(render_scene, *args):
    blade = synth.obj(render_scene, 'Blade')
    vertex = blade.matrix_world @ blade.data.vertices[0].co
    ndc = world_to_camera_view(render_scene, render_scene.camera, vertex)
    render = render_scene.render
    rendered_tips[render_scene.frame_current] = (ndc.x * render.resolution_x, (1 - ndc.y) * render.resolution_y)


bpy.app.handlers.render_post.append(capture_rendered_tip)
try:
    ok, output = export.start(bpy.context, scene, str(OUT / 'clip720.png'), 'PNG', '720')
finally:
    bpy.app.handlers.render_post.remove(capture_rendered_tip)
assert ok, output
meta720 = json.loads((OUT / 'clip720.json').read_text(encoding='utf-8'))
assert meta720['resolution'] == [1280, 720] and meta720['frames'] == frames_before, meta720['resolution']
first = bpy.data.images.load(str(OUT / 'clip720_frames' / 'frame_0001.png'))
assert tuple(first.size) == (1280, 720), tuple(first.size)
bpy.data.images.remove(first)
assert (scene.render.resolution_x, scene.render.resolution_y) == (2688, 1520)
assert abs(synth.aspect_of(scene) - 2688 / 1520) < 1e-9
visible = [record for record in meta720['frames_state'] if record['visible']]
assert visible and len(rendered_tips) == meta720['frames'], len(rendered_tips)
tip_errors = [float(np.linalg.norm(np.subtract(record['tip_px'], rendered_tips[record['frame']])))
              for record in visible]
assert max(tip_errors) < .05, (max(tip_errors), visible[int(np.argmax(tip_errors))])
results['tip_projection'] = dict(frames=len(visible), max_error_px=max(tip_errors))
full = {record['frame']: record for record in meta['frames_state']}
for record in visible[:5]:
    reference = full[record['frame']]['tip_px']
    assert abs(record['tip_px'][0] - reference[0] * 1280 / 2688) < .05, (record, reference)
results['clip720_frames'] = meta720['frames']

# Blade brightness is independent of the global brightness.
settings.preset = 'CLEAR'
settings.sequence = '2'
settings.passes = 1
synth.rebuild_plan(scene)
centre = int(round(synth.current_plan(scene)['passes'][0]['t_center'] * 25)) + 1
state = planning.state_at(synth.current_plan(scene), planning.frame_time(synth.current_plan(scene), centre))
probe = (state['tip_u'], state['tip_v'] + .25)
if STILLS:
    settings.gain, settings.blade_gain = 1.0, 1.0
    _, bright = still('blade_gain_ref', centre)
    settings.gain = .3
    _, dim = still('blade_gain_dim_ground', centre)
    blade_ref, blade_dim = mean_at(bright, *probe, .004), mean_at(dim, *probe, .004)
    ground_ref, ground_dim = mean_at(bright, .2, .9), mean_at(dim, .2, .9)
    assert abs(blade_dim - blade_ref) < .03 * blade_ref and ground_dim < .7 * ground_ref,         (blade_ref, blade_dim, ground_ref, ground_dim)
    settings.blade_gain = .4
    _, dark_blade = still('blade_gain_dark', centre)
    dark = mean_at(dark_blade, *probe, .004)
    assert dark < .8 * blade_dim, (dark, blade_dim)
    results['blade_gain'] = dict(ref=blade_ref, dim_ground=blade_dim)
settings.gain, settings.blade_gain = 1.0, 1.0

# Background list: a second (image) background, switched per pass in sequence between passes.
image_path = OUT / 'background_b.png'
pixels = np.zeros((380, 672, 4), np.float32)
pixels[..., 0] = .9
pixels[..., 3] = 1
image = bpy.data.images.new('bg_b', 672, 380)
image.pixels.foreach_set(pixels.ravel())
image.filepath_raw, image.file_format = str(image_path), 'PNG'
image.save()
bpy.data.images.remove(image)
item = settings.backgrounds.add()
item.kind, item.image_path, item.name, item.show_tower = 'IMAGE', str(image_path), 'b', False
settings.background_mode = 'SEQUENCE'
settings.sequence, settings.passes = '0, 2', 4
plan = synth.rebuild_plan(scene)
for entry in plan['passes']:
    middle = int(round(entry['t_center'] * plan['fps'])) + 1
    scene.frame_set(middle)
    assert scene[synth.SHOWN_BACKGROUND_KEY] == entry['index'] % 2, (entry['index'], scene[synth.SHOWN_BACKGROUND_KEY])
    assert synth.obj(scene, 'Tower').hide_render == (entry['index'] % 2 == 1)
    for frame in range(int(entry['t_enter'] * plan['fps']) + 2, int(entry['t_exit'] * plan['fps']) + 1):
        scene.frame_set(frame)
        assert scene[synth.SHOWN_BACKGROUND_KEY] == entry['index'] % 2, frame
settings.background_mode = 'FIXED'
settings.background_index = 0

# Recording: three snapshots (second changes brightness and background mode, third the sequence).
recorder.start_recording(scene)
settings.sequence = '0'
recorder._poll()
settings.gain, settings.blade_gain = .5, 1.5
settings.background_mode = 'SEQUENCE'
recorder._RECORDING[scene.session_uid]['since'] -= 10
recorder._poll()
recorder._poll()
recorder._RECORDING[scene.session_uid]['since'] -= 10
recorder._poll()
settings.sequence = '4'
settings.background_mode = 'FIXED'
recorder.stop_recording(scene)
snaps = recorder.snapshots(scene)
assert len(snaps) == 3, [(s['sequence'], s['gain']) for s in snaps]
assert snaps[1]['gain'] == .5 and snaps[2]['sequence'] == '4', snaps
joined = recorder.build_plan(scene, snaps, 3)
assert len(joined['passes']) == 9 and [p['level'] for p in joined['passes']][-1] == 4.0
assert settings.sequence == '4'
import glob
import tempfile
temp_before = set(glob.glob(os.path.join(tempfile.gettempdir(), 'wfrl_down_synth_*')))
# The joined plan applies each segment's settings on its first whole frame during one render.
seen = {}
_original_update = synth._segment_update


def _spy(scene_, plan_, frame_):
    _original_update(scene_, plan_, frame_)
    if scene_.get(synth.SEGMENT_KEY) is not None:
        seen.setdefault(scene_[synth.SEGMENT_KEY], round(scene_.wfrl_synth.gain, 4))


synth._segment_update = _spy
try:
    ok, output = recorder.export_recording(bpy.context, scene, str(OUT / 'recording.mp4'), 'MP4', '50')
finally:
    synth._segment_update = _original_update
assert ok, output
assert os.path.getsize(output) > 10000
assert seen == {0: round(snaps[0]['gain'], 4), 1: .5, 2: round(snaps[2]['gain'], 4)}, seen
assert not glob.glob(str(OUT / 'frame_*.png')) and not (OUT / 'recording_frames').exists()
leftover = set(glob.glob(os.path.join(tempfile.gettempdir(), 'wfrl_down_synth_*'))) - temp_before
assert not leftover, leftover
assert synth.SEGMENT_KEY not in scene
rec = json.loads((OUT / 'recording.json').read_text(encoding='utf-8'))
assert rec['frames'] == joined['frames'] and len(rec['segments']) == 3, rec['frames']
assert [s['imaging']['gain'] for s in rec['segments']] == [snaps[0]['gain'], .5, snaps[2]['gain']]
assert (scene.render.resolution_x, scene.render.resolution_y) == (2688, 1520)
assert settings.sequence == '4' and scene.frame_end == synth.current_plan(scene)['frames']
results['recording'] = dict(frames=rec['frames'], segments=len(rec['segments']))

# An annotation error before the first frame and a publication error after the last one both release the
# export and restore the recording settings.
settings.fps, settings.passes = 1, 1
recorder.start_recording(scene)
recorder.stop_recording(scene)
settings.gain = .75
saved_settings = synth.settings_dict(settings)
saved_plan = scene[synth.PLAN_KEY]
saved_filepath = scene.render.filepath
stage_sidecar = export._stage_sidecar
failed_dirs = []


def unserializable_sidecar(job):
    assert export.busy() and not job.get('rendered')
    failed_dirs.append(Path(job['temp']))
    job['sidecar']['invalid'] = object()
    stage_sidecar(job)


def refused_publication(job):
    assert export.busy() and export._on_render_post in bpy.app.handlers.render_post
    assert job['rendered'] == job['sidecar']['frames'] and job['staged_sidecar'].is_file()
    failed_dirs.append(Path(job['temp']))
    raise OSError('publication refused')


for fault, replacement, message in (('_stage_sidecar', unserializable_sidecar, 'not JSON serializable'),
                                    ('_finish_outputs', refused_publication, 'publication refused')):
    for name, submit in (('plain', export.start), ('recorded', recorder.export_recording)):
        target = OUT / f'failed_{name}.mp4'
        with patch.object(export, fault, replacement), patch.dict(export.EXPORT_SIZES, tiny=(64, 36)):
            ok, error = submit(bpy.context, scene, str(target), 'MP4', 'tiny')
        assert not ok and message in error, error
        assert not export.busy() and export._on_render_post not in bpy.app.handlers.render_post
        assert not failed_dirs[-1].exists() and not target.exists() and not target.with_suffix('.json').exists()
        assert scene.render.filepath == saved_filepath and not scene['wfrl_down_synth_export_ok']
        assert (scene.render.resolution_x, scene.render.resolution_y) == (2688, 1520)
        assert saved_settings == synth.settings_dict(settings) and saved_plan == scene[synth.PLAN_KEY]
assert len(failed_dirs) == 4
results['export_failures_cleaned'] = len(failed_dirs)

# A file with the same scene name starts with an idle recorder, including after the handler is registered twice.
recorder.register()
recorder.register()
assert bpy.app.handlers.load_pre.count(recorder._on_load_pre) == 1
reopen_path = str(OUT / 'recording-reload.blend')
scene_name = scene.name
bpy.ops.wm.save_as_mainfile(filepath=reopen_path, copy=True)
recorder.start_recording(scene)
assert recorder.is_recording(scene) and bpy.app.timers.is_registered(recorder._poll)
bpy.ops.wm.open_mainfile(filepath=reopen_path, load_ui=False)
reopened = bpy.data.scenes[scene_name]
assert not recorder.is_recording(reopened) and not bpy.app.timers.is_registered(recorder._poll)
assert recorder._on_load_pre in bpy.app.handlers.load_pre
recorder.start_recording(reopened)
recorder.unregister()
assert not recorder.is_recording(reopened) and not bpy.app.timers.is_registered(recorder._poll)
assert recorder._on_load_pre not in bpy.app.handlers.load_pre
addon.unregister()
results.update(recording_reload=True, status='PASS')
(OUT / 'result.json').write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding='utf-8')
print('DOWN_SYNTH_PASS', json.dumps(dict(frames=results['frames'], clip_frames=results['clip_frames'], recording=results['recording'], renderer=results['renderer']), ensure_ascii=False), flush=True)
