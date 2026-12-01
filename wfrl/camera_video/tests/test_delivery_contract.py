"""Host checks for synthetic camera metadata against its image, clock and geometry."""
import csv
import json
from fractions import Fraction
from pathlib import Path
import subprocess

import numpy as np
import pytest

from wfrl.camera_video import data, media, package


def write_pngs(target, size, count=1):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    f'testsrc2=size={size}:rate=15', '-frames:v', str(count),
                    '-start_number', '0', str(target)], check=True)


@pytest.fixture(scope='module')
def source():
    root = Path(__file__).resolve().parents[3]
    return data.SourceGeometry(root / 'blender_frontend/wfrl_blender/assets/mappo')


@pytest.fixture
def delivery(source, tmp_path):
    fps, count = 15, 2
    start = float(source.times[0])
    end = start + count / fps
    exposure = .025
    mount = np.eye(4)
    mount[:3, 3] = [1., -2., 3.]
    camera = dict(turbine_id=source.turbine_id, camera_mount=mount.tolist(),
                  exposure_s=exposure, resolution=[32, 18],
                  projection_matrix_camera=[[2, 0, .25, 0], [0, 3, -.5, 0],
                                            [0, 0, -1.01, -.2], [0, 0, -1, 0]],
                  intrinsics_K=[[32, 0, 11.5], [0, 27, 4], [0, 0, 1]])
    labels = data.export_frame_data(source, tmp_path, fps=fps, start_s=start, end_s=end,
                                    exposure_s=exposure, camera_mount=mount, camera_config=camera)
    render = dict(complete=True, status='complete', source_status='REVIEW_ONLY',
                  source_sha256=labels['source_sha256'], camera=camera, width=32, height=18,
                  fps=fps, start_s=start, end_s=end, frame_count=count,
                  exposure_s=exposure, exposure_samples=2)
    package.write_json(tmp_path / 'camera.json', camera)
    package.write_json(tmp_path / 'render_manifest.json', render)
    with np.load(tmp_path / 'frame_geometry.npz') as geometry:
        np.save(tmp_path / 'camera_world.npy', geometry['camera_world_transform'])
    master = tmp_path / 'master_frames'
    master.mkdir()
    write_pngs(master / '%06d.png', '32x18', count)
    records = {}
    for row in media.read_frames(tmp_path / 'frames.csv'):
        index = int(row['frame_id'])
        center = float(row['sim_time_s'])
        records[str(index)] = dict(sha256=media.sha256(master / f'{index:06d}.png'),
                                   sim_time_s=center,
                                   exposure_samples_s=[center - exposure / 4, center + exposure / 4])
    package.write_json(tmp_path / 'checks/render_frames.json', records)
    package.write_json(tmp_path / 'checks/render.json', {'complete': True})
    media.encode_video(tmp_path, fps, preset='ultrafast')
    return tmp_path


def write_camera(root, camera):
    package.write_json(root / 'camera.json', camera)
    render = package.read_json(root / 'render_manifest.json')
    render['camera'] = camera
    package.write_json(root / 'render_manifest.json', render)


def write_geometry(root, arrays):
    path = root / 'frame_geometry.npz'
    np.savez_compressed(path, **arrays)
    manifest = package.read_json(root / 'data_manifest.json')
    manifest['files'][path.name] = media.sha256(path)
    package.write_json(root / 'data_manifest.json', manifest)


def write_rows(root, rows):
    path = root / 'frames.csv'
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    digest = media.sha256(path)
    manifest = package.read_json(root / 'data_manifest.json')
    manifest['files'][path.name] = digest
    package.write_json(root / 'data_manifest.json', manifest)
    encoding = package.read_json(root / 'checks/encoding.json')
    encoding['frames_csv_sha256'] = digest
    package.write_json(root / 'checks/encoding.json', encoding)


@pytest.mark.parametrize('fault', ['fx', 'fy', 'cx', 'cy', 'K_shape', 'missing_projection',
                                   'mount', 'later_nacelle', 'nacelle_shape'])
def test_camera_calibration_must_match_projection_and_mount(delivery, fault):
    camera = package.read_json(delivery / 'camera.json')
    indices = {'fx': (0, 0), 'fy': (1, 1), 'cx': (0, 2), 'cy': (1, 2)}
    if fault in indices:
        i, j = indices[fault]
        camera['intrinsics_K'][i][j] += 1
    elif fault == 'K_shape':
        camera['intrinsics_K'] = camera['intrinsics_K'][:1]
    elif fault == 'missing_projection':
        del camera['projection_matrix_camera']
    elif fault == 'mount':
        camera['camera_mount'][0][3] += 1
    else:
        with np.load(delivery / 'frame_geometry.npz') as geometry:
            arrays = dict(geometry)
        nacelles = arrays['nacelle_world_transform']
        if fault == 'later_nacelle':
            nacelles[-1, 0, 3] += 1
        else:
            arrays['nacelle_world_transform'] = nacelles[:1]
        write_geometry(delivery, arrays)
    write_camera(delivery, camera)
    with pytest.raises(ValueError, match='(?i)intrinsic|projection|mount|nacelle'):
        package.seal_package(delivery)


@pytest.mark.parametrize('field,value', [('video_time_base', {'numerator': 1, 'denominator': 20}),
                                         ('duration_s', 9.0)])
def test_declared_clock_must_match_actual_mp4(delivery, field, value):
    path = delivery / 'data_manifest.json'
    package.seal_package(delivery)
    manifest = package.read_json(path)
    manifest['time_contract'][field] = value
    package.write_json(path, manifest)
    with pytest.raises(ValueError, match='(?i)time.base|duration'):
        package.seal_package(delivery)
    with pytest.raises(ValueError, match='(?i)time.base|duration'):
        package.verify_package(delivery)


def test_container_duration_must_match_video_track(delivery):
    video = delivery / 'video.mp4'
    muxed = delivery / 'longer.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-f', 'lavfi', '-i',
                    'anullsrc', '-t', '0.5', '-c:v', 'copy', '-video_track_timescale', '15',
                    '-c:a', 'aac', str(muxed)], check=True)
    muxed.replace(video)
    times = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                       '-show_entries', 'stream=duration_ts,time_base:format=duration',
                       '-of', 'json', str(video)]))
    track = times['streams'][0]
    assert track['duration_ts'] * Fraction(track['time_base']) == Fraction(2, 15)
    assert Fraction(times['format']['duration']) > Fraction(2, 15)
    encoding = package.read_json(delivery / 'checks/encoding.json')
    encoding['video_sha256'] = media.sha256(video)
    package.write_json(delivery / 'checks/encoding.json', encoding)
    with pytest.raises(ValueError, match='(?i)duration'):
        package.seal_package(delivery)


@pytest.mark.parametrize('fault', ['zero', 'boolean', 'fractional', 'nested_sample',
                                   'camera_width', 'interval_width'])
def test_exposure_evidence_must_match_each_interval(delivery, fault):
    render_path = delivery / 'render_manifest.json'
    records_path = delivery / 'checks/render_frames.json'
    render = package.read_json(render_path)
    records = package.read_json(records_path)
    if fault == 'camera_width':
        render['camera']['exposure_s'] = .010
        package.write_json(delivery / 'camera.json', render['camera'])
    elif fault == 'interval_width':
        rows = media.read_frames(delivery / 'frames.csv')
        row = rows[-1]
        row['exposure_start_s'] = float(row['exposure_start_s']) - .75e-9
        row['exposure_end_s'] = float(row['exposure_end_s']) + .75e-9
        write_rows(delivery, rows)
    else:
        render['exposure_samples'] = {'zero': 0, 'boolean': True, 'fractional': 1.5,
                                      'nested_sample': 1}[fault]
        for record in records.values():
            samples = [] if fault == 'zero' else [record['sim_time_s']]
            record['exposure_samples_s'] = [samples] if fault == 'nested_sample' else samples
    package.write_json(render_path, render)
    package.write_json(records_path, records)
    with pytest.raises(ValueError, match='(?i)exposure'):
        package.seal_package(delivery)


def test_encoding_rejects_mixed_master_dimensions(tmp_path):
    master = tmp_path / 'master_frames'
    master.mkdir()
    write_pngs(master / '000000.png', '32x18')
    write_pngs(master / '000001.png', '16x18')
    (tmp_path / 'frames.csv').write_text('frame_id,video_pts\n0,0\n1,1\n', encoding='utf-8')
    with pytest.raises(ValueError) as caught:
        media.encode_video(tmp_path, 15)
    assert all(text in str(caught.value) for text in ('000001.png', '16x18', '32x18'))
    assert not (tmp_path / 'checks/encoding.pending.json').exists()
    assert not (tmp_path / 'video.mp4').exists()


@pytest.mark.parametrize('indices', [(1,), (0, 1)], ids=['mixed', 'all_wrong'])
def test_sealing_checks_each_master_against_delivery_size(delivery, indices):
    encoding = package.read_json(delivery / 'checks/encoding.json')
    records = package.read_json(delivery / 'checks/render_frames.json')
    for index in indices:
        frame = delivery / 'master_frames' / f'{index:06d}.png'
        write_pngs(frame, '16x18')
        digest = media.sha256(frame)
        records[str(index)]['sha256'] = encoding['master_sha256'][frame.name] = digest
    package.write_json(delivery / 'checks/render_frames.json', records)
    package.write_json(delivery / 'checks/encoding.json', encoding)
    with pytest.raises(ValueError) as caught:
        package.seal_package(delivery)
    assert all(text in str(caught.value) for text in (f'{indices[0]:06d}.png', '16x18', '32x18'))


def test_master_size_must_match_calibrated_render(delivery):
    render = package.read_json(delivery / 'render_manifest.json')
    camera = render['camera']
    render['width'] = camera['resolution'][0] = 16
    camera['intrinsics_K'][0] = [16, 0, 5.5]
    package.write_json(delivery / 'render_manifest.json', render)
    package.write_json(delivery / 'camera.json', camera)
    with pytest.raises(ValueError) as caught:
        package.seal_package(delivery)
    assert all(text in str(caught.value) for text in ('000000.png', '32x18', '16x18'))


@pytest.mark.parametrize('fault', ['wall_nan', 'tip_nan', 'height', 'horizontal', 'shape', 'units'])
def test_valid_clearance_needs_world_geometry_in_metres(delivery, fault):
    with np.load(delivery / 'frame_geometry.npz') as geometry:
        arrays = dict(geometry)
    frame, blade = np.argwhere(arrays['clearance_valid'])[0]
    wall = arrays['nearest_tower_world_m']
    if fault == 'wall_nan':
        wall[frame, blade] = np.nan
    elif fault == 'tip_nan':
        arrays['tip_reference_world_m'][frame, blade, 0] = np.nan
    elif fault == 'height':
        wall[frame, blade, 2] += 1
    elif fault == 'horizontal':
        wall[frame, blade, :2] = arrays['tip_reference_world_m'][frame, blade, :2]
    elif fault == 'shape':
        arrays['nearest_tower_world_m'] = wall[:1]
    else:
        path = delivery / 'data_manifest.json'
        manifest = package.read_json(path)
        manifest['coordinates'] = manifest['coordinates'].replace('metres', 'centimetres')
        package.write_json(path, manifest)
    write_geometry(delivery, arrays)
    with pytest.raises(ValueError, match='(?i)clearance|coordinate|metres'):
        package.seal_package(delivery)


def test_consistent_delivery_preserves_signed_and_missing_clearances(delivery):
    rows = media.read_frames(delivery / 'frames.csv')
    with np.load(delivery / 'frame_geometry.npz') as geometry:
        valid = geometry['clearance_valid']
        frame, blade = np.argwhere(valid)[0]
        assert np.isnan(geometry['nearest_tower_world_m'][~valid]).all() and not valid.all()
    field = f'clearance_b{blade + 1}_m'
    rows[frame][field] = -abs(float(rows[frame][field]))
    write_rows(delivery, rows)
    manifest = package.seal_package(delivery)
    assert manifest['time_base'] == '1/15'
    assert manifest['time_contract']['duration_s'] == pytest.approx(2 / 15, abs=1e-9, rel=0)
    assert manifest['time_contract'] == manifest['data']['time_contract']
    assert package.verify_package(delivery)['valid']


@pytest.mark.parametrize('blade_id', [0, -1, 4, 1.9, 1.0, '1', True, None])
def test_event_blade_id_must_be_integer_and_error_names_time(blade_id):
    geometry = data.SourceGeometry.__new__(data.SourceGeometry)
    geometry.measurements = [{'time_s': 117.25, 'blade_id': blade_id, 'center_truth_m': 3.}]
    geometry.sample = lambda _: {'clearance_m': [1., 2., 3.]}
    with pytest.raises(ValueError) as caught:
        geometry.audit_events()
    assert 'blade_id' in str(caught.value) and '117.25' in str(caught.value)
