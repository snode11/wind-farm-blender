"""Validated telemetry arrays and scene-owned replay recording."""
import json
from pathlib import Path

import numpy as np


def _read_telemetry(path, manifest, times, readers, *, _source=None):
    """Read matching telemetry and retain numeric arrays for interpolation."""
    if 'telemetry.json' not in manifest['files']:
        return None
    if _source is not None and _source.path != Path(path).resolve():
        raise ValueError('verified source belongs to another package')
    extra = (_source.telemetry if _source is not None else
             json.loads((Path(path) / 'telemetry.json').read_text(encoding='utf-8')))
    if extra is None:
        return None
    if (extra['schema'] != 'wfrl.farm-telemetry.v1'
            or extra['geometry_sha256'] != manifest['files']['geometry.npz']
            or not np.array_equal(extra['times'], times)
            or set(extra['turbines']) != set(readers)):
        raise ValueError('Telemetry and geometry do not match')
    sources = extra.get('sources')
    if not isinstance(sources, dict) or set(sources) != set(readers):
        raise ValueError('Telemetry source identities do not match turbines')
    for tid, channels in extra['turbines'].items():
        source = sources[tid]
        if (not isinstance(source, dict) or not isinstance(source.get('sha256'), str)
                or not source['sha256'].strip()):
            raise ValueError('Missing telemetry source digest: ' + tid)
        if not isinstance(channels, dict):
            raise ValueError('Invalid telemetry channels: ' + tid)
        for name, record in channels.items():
            if (not name.strip() or not isinstance(record, dict)
                    or any(not isinstance(record.get(key), str) or not record[key].strip()
                           for key in ('unit', 'source_channel'))):
                raise ValueError('Missing telemetry unit/source_channel: ' + tid + '/' + name)
            values = np.asarray(record['values'])
            if values.dtype.kind not in 'fiu':
                raise TypeError('Invalid telemetry numeric samples: ' + tid + '/' + name)
            if values.shape != times.shape or not np.isfinite(values).all():
                raise ValueError('Invalid telemetry samples')
            if any(isinstance(value, (bool, np.bool_)) for value in record['values']):
                raise TypeError('Invalid telemetry numeric samples: ' + tid + '/' + name)
            record['values'] = np.asarray(values, dtype=float)
    return extra


def record_telemetry(self, scene, pose=None, *, time_s=None):
    if not scene.wfrl_channel_telemetry:
        return
    from . import clearance_replay, charts
    if time_s is None:
        value = clearance_replay.sample(scene)
        if value is None:
            return
        time_s = value['time_s']
    if time_s == self.last_telemetry_frame:
        return
    if pose is None:
        from .farm_flex_geometry import _interpolate_poses
        i = int(np.clip(np.searchsorted(self.times, time_s, side='right') - 1, 0, len(self.times) - 2))
        alpha = float(np.clip((time_s - self.times[i]) / (self.times[i + 1] - self.times[i]), 0, 1))
        pose = _interpolate_poses(self.poses[i], self.poses[i + 1], alpha)
    if self.last_telemetry_frame is not None and time_s < self.last_telemetry_frame:
        charts.clear(scene=scene)
    extra = {}
    if self.telemetry:
        for tid, channels in self.telemetry['turbines'].items():
            extra[tid] = {name: dict(value=float(np.interp(time_s, self.times, record['values'])),
                                    unit=record['unit'], source_channel=record['source_channel'],
                                    source_sha256=self.telemetry['sources'][tid]['sha256'])
                          for name, record in channels.items()}
    charts.record_farm(time_s, pose, self.manifest, extra, scene=scene)
    scene['wfrl_yaw_deg'] = pose[:, 0].tolist()
    scene['wfrl_pitch_deg'] = pose[:, 3:].mean(axis=1).tolist()
    scene['wfrl_rpm'] = pose[:, 2].tolist()
    scene['wfrl_telemetry_time_s'] = time_s
    self.last_telemetry_frame = time_s
