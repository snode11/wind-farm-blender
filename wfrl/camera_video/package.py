"""Seal and verify a camera delivery without upgrading its source validity."""
from __future__ import annotations

from fractions import Fraction
import json
import math
import os
from pathlib import Path

from .media import read_frames, sha256, validate_video
from .publication import open_staging


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        temporary, handle = open_staging(path.parent, '.camera-json-', preserve_mode_of=path, text=True)
        with handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _validate_labels(rows, geometry):
    """Check each signed CSV clearance against its same-height world coordinates."""
    import numpy as np
    if geometry['clearance_valid'].shape != (len(rows), 3):
        raise ValueError('Geometry clearance validity shape mismatch')
    tips = geometry.get('tip_reference_world_m')
    walls = geometry.get('nearest_tower_world_m')
    shape = (len(rows), 3, 3)
    if any(points is None or points.shape != shape or points.dtype.kind not in 'fiu' for points in (tips, walls)):
        raise ValueError('Clearance coordinates require one XYZ tip and wall point per frame and blade')
    for index, row in enumerate(rows):
        for name, field in [('rpm', 'rpm'), *[(f'clearance_b{b}', f'clearance_b{b}_m') for b in (1, 2, 3)]]:
            valid = row[name + '_valid']
            reason = row[name + '_reason']
            if valid not in ('True', 'False') or not reason:
                raise ValueError(f'Invalid CSV validity or reason: {name}')
            if valid == 'True':
                if not math.isfinite(float(row[field])) or reason != 'valid':
                    raise ValueError(f'Invalid CSV measurement: {field}')
            elif row[field] != '' or reason == 'valid':
                raise ValueError(f'Missing CSV measurement must be empty with a reason: {field}')
        expected = [row[f'clearance_b{b}_valid'] == 'True' for b in (1, 2, 3)]
        if not np.array_equal(geometry['clearance_valid'][index], expected):
            raise ValueError('Geometry/CSV clearance validity mismatch')
        for blade, valid in enumerate(expected):
            tip, wall = tips[index, blade], walls[index, blade]
            if not valid:
                if not np.isnan(wall).all():
                    raise ValueError(f'Missing clearance requires a NaN wall point at frame {index}, blade {blade + 1}')
                continue
            distance = abs(float(row[f'clearance_b{blade + 1}_m']))
            if (not np.isfinite(tip).all() or not np.isfinite(wall).all()
                    or not math.isclose(tip[2], wall[2], rel_tol=0, abs_tol=1e-9)
                    or not math.isclose(math.dist(tip[:2], wall[:2]), distance, rel_tol=0, abs_tol=1e-9)):
                raise ValueError(f'Clearance coordinates disagree with CSV at frame {index}, blade {blade + 1}')


def _verified_time_contract(contract, fps, frame_count):
    """Reconcile the source interval with the verified CFR track."""
    tick = Fraction(1, fps)
    base = contract.get('video_time_base')
    if not isinstance(base, dict):
        raise ValueError('Missing video time base')
    terms = [base.get(key) for key in ('numerator', 'denominator')]
    if (any(type(n) not in (int, float) or not n > 0 or n % 1 != 0 for n in terms)
            or Fraction(int(terms[0]), int(terms[1])) != tick):
        raise ValueError('Declared video time base differs from the MP4 time base')
    track_duration = float(frame_count * tick)
    interval = float(contract['end_s']) - float(contract['start_s'])
    duration = contract.get('duration_s')
    if (type(duration) not in (int, float)
            or not math.isclose(duration, track_duration, rel_tol=0, abs_tol=1e-9)
            or not math.isclose(interval, track_duration, rel_tol=0, abs_tol=1e-9)):
        raise ValueError('Declared duration or simulation interval differs from the MP4 duration')
    return {**contract, 'duration_s': interval,
            'video_time_base': {'numerator': tick.numerator, 'denominator': tick.denominator}}


def _build_manifest(directory, *, ffprobe='ffprobe'):
    """Hash a complete file delivery. Streaming/optical acceptance stays separate."""
    root = Path(directory)
    data = read_json(root / 'data_manifest.json')
    render = read_json(root / 'render_manifest.json')
    camera = read_json(root / 'camera.json')
    rows = read_frames(root / 'frames.csv')
    fps = data['time_contract']['fps']
    if not render.get('complete') or render.get('status') != 'complete':
        raise ValueError('Rendering is not complete')
    if data['source_status'] != 'REVIEW_ONLY' or render['source_status'] != 'REVIEW_ONLY':
        raise ValueError('Source review status must be retained')
    if camera != render['camera']:
        raise ValueError('Camera settings differ from the rendered configuration')
    if 'resolution' in camera and camera['resolution'] != [render['width'], render['height']]:
        raise ValueError('Camera calibration resolution differs from renderer configuration')
    from .data import WORLD_COORDINATES, camera_mount_matrix, frame_schedule, validate_camera_intrinsics
    validate_camera_intrinsics(camera, (render['width'], render['height']))
    mount = camera_mount_matrix(camera.get('camera_mount'))
    contract = data['time_contract']
    if len(rows) != contract['frame_count']:
        raise ValueError('CSV count differs from time contract')
    if data['turbine_id'] != camera['turbine_id']:
        raise ValueError('Data and camera target turbines differ')
    schedule = frame_schedule(contract['start_s'], contract['end_s'], fps, contract['exposure_s'])
    fps = int(fps)
    if len(schedule) != len(rows):
        raise ValueError('Duration differs from CSV frame count')
    count = render.get('exposure_samples')
    if type(count) is not int or count < 1:
        raise ValueError('Rendered exposure_samples must be a positive integer')
    exposure = camera.get('exposure_s')
    if (type(exposure) not in (int, float) or not 0 < exposure <= 1 / fps
            or not math.isclose(exposure, contract['exposure_s'], rel_tol=0, abs_tol=1e-12)):
        raise ValueError('Camera exposure differs from the frame exposure')
    for row, expected in zip(rows, schedule):
        if row['turbine_id'] != data['turbine_id']:
            raise ValueError('CSV target turbine mismatch')
        for field in ('video_time_s', 'sim_time_s', 'exposure_start_s', 'exposure_end_s'):
            if not math.isfinite(float(row[field])) or abs(float(row[field]) - expected[field]) > 1e-9:
                raise ValueError(f'CSV time contract mismatch: {field}')
        width_s = float(row['exposure_end_s']) - float(row['exposure_start_s'])
        if not math.isclose(width_s, exposure, rel_tol=0, abs_tol=1e-9):
            raise ValueError(f"CSV exposure interval width differs from camera exposure at frame {row['frame_id']}")
    for key in ('fps', 'start_s', 'end_s', 'frame_count', 'exposure_s'):
        if not math.isclose(float(contract[key]), float(render[key]), rel_tol=0, abs_tol=1e-9):
            raise ValueError(f'Data/render time contract mismatch: {key}')
    required_sources = {'manifest.json', 'data.json', 'geometry.npz', 'tower-motion.npz', 'reference-surfaces.npz'}
    if not required_sources.issubset(data['source_sha256']) or data['source_sha256'] != render['source_sha256']:
        raise ValueError('Data/render source digest set mismatch')
    for name, digest in data['files'].items():
        if sha256(root / name) != digest:
            raise ValueError(f'Data export integrity mismatch: {name}')
    import numpy as np
    rendered_camera = np.load(root / 'camera_world.npy', allow_pickle=False)
    with np.load(root / 'frame_geometry.npz', allow_pickle=False) as geometry:
        expected_shape = (len(rows), 4, 4)
        label_camera = geometry['camera_world_transform']
        if rendered_camera.shape != expected_shape or label_camera.shape != expected_shape:
            raise ValueError('Camera world transform frame count mismatch')
        if (geometry['camera_transform_valid'].shape != (len(rows),)
                or not np.array_equal(geometry['camera_transform_valid'], np.ones(len(rows), dtype=bool))
                or not np.isfinite(rendered_camera).all()
                or not np.isfinite(label_camera).all() or not np.allclose(
                rendered_camera, label_camera, atol=1e-4, rtol=0)):
            raise ValueError('Rendered camera and label camera world transforms differ')
        nacelle = geometry.get('nacelle_world_transform')
        if nacelle is None or nacelle.shape != expected_shape or not np.isfinite(nacelle).all():
            raise ValueError('Expected a finite nacelle world transform for each frame')
        mounted = nacelle @ mount
        if (not np.allclose(label_camera, mounted, atol=1e-4, rtol=0)
                or not np.allclose(rendered_camera, mounted, atol=1e-4, rtol=0)):
            raise ValueError('Frame camera transforms differ from the nacelle world transform and camera mount')
        if not np.array_equal(geometry['frame_id'], np.arange(len(rows))):
            raise ValueError('Geometry/CSV frame ID mismatch')
        if geometry['sim_time_s'].shape != (len(rows),) or not np.allclose(
                geometry['sim_time_s'], [float(r['sim_time_s']) for r in rows], atol=1e-10, rtol=0):
            raise ValueError('Geometry/CSV simulation time mismatch')
        if data.get('coordinates') != WORLD_COORDINATES:
            raise ValueError('Clearance coordinates must be FAST.Farm world XYZ in metres')
        _validate_labels(rows, geometry)
    masters = sorted((root / 'master_frames').glob('*.png'))
    verification = validate_video(root / 'video.mp4', root / 'frames.csv', fps, ffprobe=ffprobe,
                                  master_frames=masters, master_size=(render['width'], render['height']))
    contract = _verified_time_contract(contract, fps, verification['frame_count'])
    data['time_contract'] = contract
    encoding = read_json(root / 'checks' / 'encoding.json')
    if encoding['video_sha256'] != verification['video_sha256']:
        raise ValueError('Video changed after encoding acceptance')
    if encoding['frames_csv_sha256'] != verification['frames_csv_sha256']:
        raise ValueError('Frame labels changed after encoding acceptance')
    if (verification['width'], verification['height']) != (render['width'], render['height']):
        raise ValueError(f"video.mp4 is {verification['width']}x{verification['height']}, "
                         f"expected {render['width']}x{render['height']} from the renderer")
    master_hashes = {p.name: sha256(p) for p in masters}
    if len(master_hashes) != len(rows) or master_hashes != encoding['master_sha256']:
        raise ValueError('Lossless masters changed after encoding')
    records = read_json(root / 'checks' / 'render_frames.json')
    if {f'{int(i):06d}.png': record['sha256'] for i, record in records.items()} != master_hashes:
        raise ValueError('Master frames differ from rendering records')
    for row in rows:
        record = records[str(row['frame_id'])]
        if not math.isfinite(record['sim_time_s']) or abs(record['sim_time_s'] - float(row['sim_time_s'])) > 1e-9:
            raise ValueError('Render and CSV center time mismatch')
        shutter = np.asarray(record.get('exposure_samples_s'))
        if shutter.shape != (count,) or shutter.dtype.kind not in 'fiu':
            raise ValueError(f"Expected {count} numeric exposure samples at frame {row['frame_id']}")
        center = float(row['sim_time_s'])
        expected_shutter = [center + ((i + .5) / count - .5) * exposure for i in range(count)]
        if not np.allclose(shutter, expected_shutter, atol=1e-9, rtol=0):
            raise ValueError('Rendered exposure times differ from time contract')
    files = {}
    for name in ('data_manifest.json', 'render_manifest.json', 'camera.json',
                 'frames.csv', 'frame_geometry.npz', 'camera_world.npy', 'video.mp4',
                 'checks/encoding.json', 'checks/render_frames.json', 'checks/render.json'):
        files[name] = sha256(root / name)
    identity = {'files': files, 'master_frames': master_hashes}
    import hashlib
    dataset_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    manifest = {
        'schema': 'wfrl.camera-video.v1', 'dataset_id': dataset_id,
        'status': 'REVIEW_ONLY', 'description': '基于仿真数据的合成相机视频',
        'file_delivery_verified': True,
        'acceptance': {'file_alignment': 'passed', 'optical_convergence': 'see render checks',
                       'rtsp': 'separate session evidence required',
                       'thirty_minute_stability': 'not implied by file verification'},
        'frame_count': len(rows), 'fps': fps, 'time_base': f'1/{fps}',
        'width': verification['width'], 'height': verification['height'],
        'time_contract': contract,
        'data': data, 'render': render, 'camera': camera,
        'files': files, 'master_frames': master_hashes,
    }
    return manifest


def seal_package(directory, *, ffprobe='ffprobe'):
    manifest = _build_manifest(directory, ffprobe=ffprobe)
    write_json(Path(directory) / 'manifest.json', manifest)
    return manifest


def verify_package(directory, *, ffprobe='ffprobe'):
    root = Path(directory)
    manifest = read_json(root / 'manifest.json')
    if manifest.get('schema') == 'wfrl.camera-video-loop.v1':
        from .loop import verify_loop
        return verify_loop(root, ffprobe=ffprobe)
    if manifest['schema'] != 'wfrl.camera-video.v1' or manifest['status'] != 'REVIEW_ONLY':
        raise ValueError('Unsupported camera video manifest or source status')
    actual = _build_manifest(root, ffprobe=ffprobe)
    if actual != manifest:
        raise ValueError('Manifest identity, metadata or file integrity mismatch')
    report = {'valid': True, 'dataset_id': actual['dataset_id'], 'frame_count': actual['frame_count'],
              'fps': actual['fps'], 'width': actual['width'], 'height': actual['height'],
              'status': actual['status']}
    write_json(root / 'checks' / 'package-verification.json', report)
    return report
