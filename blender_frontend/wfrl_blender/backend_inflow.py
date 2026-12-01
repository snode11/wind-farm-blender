"""Bounded backend inflow history for illustrative, simulation-clock tracers."""
import json
import math
from bisect import bisect_right

KEY = 'wfrl_cinematic_inflow_history'


def record(scene, payload):
    inflow = (payload.get('scene') or {}).get('inflow') or {}
    stamp = payload.get('timestamp') or {}
    wind = (payload.get('farm') or {}).get('wind_speed')
    bts = inflow.get('turbulence') or inflow.get('speed_role') == 'overridden_by_bts'
    scene['wfrl_wind_coordinates'] = json.dumps(payload.get('wind_coordinates') or {})
    try:
        if wind is not None or bts:
            if (not isinstance(wind, dict) or wind.get('validity') != 'valid'
                    or wind.get('fidelity') not in ('DIRECT', 'EXPORTED') or wind.get('unit') != 'm/s'
                    or type(wind.get('value')) not in (float, int)
                    or not 0 <= wind['source_age_seconds'] < wind['stale_after_seconds']):
                raise ValueError('Farm inflow unavailable')
            speed = wind['value']
        else:
            speed = inflow['speed']
        sample = [float(stamp['value']), float(speed),
                  math.radians(270 - float(inflow['direction']))]
        if not all(math.isfinite(v) for v in sample) or sample[1] < 0:
            raise ValueError('Invalid inflow sample')
    except (KeyError, TypeError, ValueError, OverflowError):
        scene['wfrl_cinematic_inflow_valid'] = False
        scene.pop('wfrl_wind_speed_mps', None)
        if bts:
            scene.pop(KEY, None)
        return False
    history = json.loads(scene.get(KEY, '[]'))
    if history and sample[0] < history[-1][0]:
        history = []  # backend reset/rewind starts a new timeline
    previous = history[-1] if history else None
    distance = (previous[3] + (sample[0] - previous[0]) * previous[1]) if previous and len(previous) > 3 else 0.0
    sample.append(distance)
    if history and sample[0] == history[-1][0]:
        history[-1] = sample
    else:
        history.append(sample)
    scene[KEY] = json.dumps(history[-2048:])
    scene['wfrl_cinematic_inflow_valid'] = True
    scene['wfrl_cinematic_backend_time'] = sample[0]
    scene['wfrl_wind_speed_mps'] = sample[1]
    scene['wfrl_wind_direction_deg'] = float(inflow['direction'])
    objects = getattr(scene, 'objects', {})
    for index, y in enumerate((-72., 30., 132.), 1):
        shaft = objects.get(f'WFRL.Inflow.Arrow{index}.Shaft')
        head = objects.get(f'WFRL.Inflow.Arrow{index}.Head')
        if shaft is not None:
            shaft.rotation_euler[2] = sample[2]
        if head is not None:
            head.rotation_euler[2] = sample[2]
            head.location = (60.+42.*math.cos(sample[2]), y+42.*math.sin(sample[2]), 1.)
    return True


def history(scene):
    return json.loads(scene.get(KEY, '[]'))


def sample(rows, at):
    """Hold measured snapshots; never invent a future wind transition."""
    i = max(0, bisect_right(rows, at, key=lambda row: row[0]) - 1)
    return rows[i][1], rows[i][2]


def active(scene):
    return scene.get('wfrl_scene_kind') == 'live' and bool(scene.get('wfrl_cinematic_inflow_valid', False))
