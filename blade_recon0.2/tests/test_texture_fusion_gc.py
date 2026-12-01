"""Host checks for input identity, texel sampling, registration and texture delivery."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from scipy.ndimage import gaussian_filter1d

from atlas import Atlas
from camera import Camera
from input_adapter import InputSequence
from model import Rotor, TurbineConfig
from raster import vertex_frames
from recon import segment
from test_input_recon import bundle, legacy
import texture


def fusion_args(root, masks=None):
    return SimpleNamespace(data=root, masks=masks, max_frames=0, skip=0, exposure_ms=0.,
                           fusion='best', register=False)


def reconstruction(source):
    frames = []
    while (record := source.read()) is not None:
        frames.append({'frame': record.frame, 't': record.t, 'state': [0.] * 13,
                       'observed_sections': np.zeros((3, source.cfg.n_sections), int).tolist()})
    source.close()
    return {'frames': frames, 'input_access_log': source.access_log,
            'input_contract': source.metadata}


@pytest.mark.parametrize('changed', ['rgb', 'mask', 'cameras', 'video', 'mask_source'])
def test_static_fusion_rejects_replaced_inputs(tmp_path, changed):
    legacy(tmp_path, {'A': [0]})
    masks = tmp_path / 'masks'
    (masks / 'A').mkdir(parents=True)
    mask = masks / 'A/000000.png'
    assert cv2.imwrite(str(mask), np.full((12, 16), 255, np.uint8))
    if changed == 'video':
        video = tmp_path / 'A.mp4'
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'mp4v'), 10., (16, 12))
        assert writer.isOpened()
        writer.write(np.full((12, 16, 3), 100, np.uint8))
        writer.release()
    source = InputSequence(tmp_path, None if changed == 'mask_source' else masks, segment)
    result = reconstruction(source)
    if changed == 'rgb':
        assert cv2.imwrite(str(tmp_path / 'A/000000.png'), np.full((12, 16, 3), 80, np.uint8))
    elif changed == 'mask':
        assert cv2.imwrite(str(mask), np.zeros((12, 16), np.uint8))
    elif changed == 'cameras':
        with (tmp_path / 'cameras.json').open('ab') as stream:
            stream.write(b'\n')
    elif changed == 'video':
        with video.open('ab') as stream:
            stream.write(b'\0')
    rotor = Rotor(source.cfg)
    with pytest.raises(ValueError, match='hash|mask source|identity'):
        texture.run_pass(fusion_args(tmp_path, masks), rotor, Atlas(rotor.tpl, 1., 8), result)


def test_static_legacy_provenance_reports_paths_only(tmp_path):
    legacy(tmp_path, {'A': [7, 19]})
    source = InputSequence(tmp_path, segmenter=segment)
    result = reconstruction(source)
    result['input_access_log'] = [{k: entry[k] for k in ('path', 'role')}
                                  for entry in result['input_access_log']]
    result['input_contract'] = {'mode': 'legacy-static', 'mask_source': 'automatic segmentation'}
    rotor = Rotor(source.cfg)
    args = fusion_args(tmp_path)
    args.max_frames = 1
    acc, _ = texture.run_pass(args, rotor, Atlas(rotor.tpl, 1., 8), result)
    assert acc.input_contract['reconstruction_input_provenance_checked'] is False
    assert acc.input_contract['reconstruction_input_provenance_scope'] == 'paths_only'


def test_sparse_static_fusion_requires_every_selected_role_and_digest(tmp_path):
    legacy(tmp_path, {'A': [7, 19, 42]})
    masks = tmp_path / 'masks'
    (masks / 'A').mkdir(parents=True)
    for frame in (7, 19, 42):
        assert cv2.imwrite(str(masks / 'A' / f'{frame:06d}.png'), np.full((12, 16), 255, np.uint8))
    source = InputSequence(tmp_path, masks, segment)
    result = reconstruction(source)
    del result['frames'][1]
    (tmp_path / 'A/000019.png').write_bytes(b'unselected')
    (masks / 'A/000019.png').unlink()
    rotor = Rotor(source.cfg)
    args, atlas = fusion_args(tmp_path, masks), Atlas(rotor.tpl, 1., 8)
    acc, _ = texture.run_pass(args, rotor, atlas, result)
    assert acc.input_contract['reconstruction_input_provenance_scope'] == 'sha256'
    for entry in acc.input_contract['access_log']:
        data = Path(entry['path']).read_bytes()
        assert entry['sha256'] == hashlib.sha256(data).hexdigest()
        assert entry['bytes'] == len(data)
        if 'camera' in entry:
            assert entry['camera'] == 'A' and entry['frame'] in (7, 42)
    selected_mask = next(a for a in result['input_access_log']
                         if a.get('frame') == 42 and a['role'] == 'explicit_mask')
    del selected_mask['sha256']
    with pytest.raises(ValueError, match='hash'):
        texture.run_pass(args, rotor, atlas, result)
    result['input_access_log'].remove(selected_mask)
    with pytest.raises(ValueError, match='identity'):
        texture.run_pass(args, rotor, atlas, result)


def test_truncated_reconstruction_sidecar_fuses_without_unused_frame(tmp_path):
    manifest = bundle(tmp_path, frames=(7, 19, 42))
    observations = []
    for frame in manifest['frames'][:2]:
        camera = frame['cameras'][0]
        observations.append({'frame': frame['frame'], 't': frame['t'], 'camera': 'A',
                             'uv': [7., 5.], 'accept': False, 'status': 'fixture', 'quality': {},
                             'rgb_sha256': hashlib.sha256((tmp_path / camera['rgb']).read_bytes()).hexdigest()})
    anchor = {k: observations[0][k] for k in ('frame', 't', 'camera', 'uv', 'rgb_sha256')}
    sidecar = tmp_path / 'tracks.json'
    sidecar.write_text(json.dumps({'schema': 'blade-texture-geometry.v1',
        'pixel_coordinates': 'original_image_pixel_centers',
        'provenance': {'role': 'solver_rgb_observations', 'method': 'RGB fixture',
                       'allowed_inputs': ['declared_rgb']},
        'tracks': [{'id': 'A', 'anchor': anchor, 'observations': observations}]}))
    # The third file is declared, but its bytes are unavailable to either command.
    (tmp_path / manifest['frames'][2]['cameras'][0]['rgb']).unlink()
    alg = Path(texture.__file__).parent
    out = tmp_path / 'out'
    subprocess.run([sys.executable, '-B', str(alg / 'recon.py'), '--data', str(tmp_path),
                    '--out', str(out), '--max-frames', '2', '--texture-observations', str(sidecar)],
                   check=True, capture_output=True, text=True)
    recon = out / 'recon.json'
    assert [f['frame'] for f in json.loads(recon.read_text())['frames']] == [7, 19]
    run = subprocess.run([sys.executable, '-B', str(alg / 'texture.py'), '--data', str(tmp_path),
                          '--recon', str(recon), '--atlas-dr', '1', '--atlas-cols', '8'],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    saved = json.loads((out / 'texture/texture.json').read_text())['input_contract']
    assert [f['frame'] for f in saved['frames']] == [7, 19]
    assert saved['solver_sidecar_provenance'][0]['planned_observations'] == 2
    assert manifest['frames'][2]['cameras'][0]['rgb'] not in [a['path'] for a in saved['access_log']]


def test_fusion_frames_only_include_positive_contributions(tmp_path, monkeypatch):
    bundle(tmp_path, frames=(7, 9, 12, 19, 42))
    source = InputSequence(tmp_path)
    result = reconstruction(source)
    for row in result['frames']:
        row['observed_sections'] = np.ones((3, source.cfg.n_sections), int).tolist()
    result['frames'][1]['reconstruction_valid'] = False
    rotor = Rotor(source.cfg)
    atlas = Atlas(rotor.tpl, 1., 8)
    def views(rotor, atlas, cameras, images, *args):
        pixel = images[0][0, 0]
        if pixel == 102:
            return []
        value = np.ones((2, atlas.W), np.float32)
        weight = value if pixel == 104 else np.zeros_like(value)
        return [('A', 0, slice(0, 2), value, weight, value, value)]
    monkeypatch.setattr(texture, 'frame_views', views)
    args = fusion_args(tmp_path)
    args.skip = 1
    acc, shifts = texture.run_pass(args, rotor, atlas, result)
    texture.write_outputs(tmp_path / 'tex', atlas, acc, rotor, shifts, args)
    data = json.loads((tmp_path / 'tex/texture.json').read_text())
    assert data['fusion_frames'] == [{'frame': 42, 't': 4.2}]


@pytest.mark.parametrize('row', [0, 5, -1], ids=['root', 'interior', 'tip'])
def test_single_observed_span_row_has_projected_footprint(row):
    rotor = Rotor(TurbineConfig(n_sections=40, n_ring=32))
    atlas = Atlas(rotor.tpl, dr=1., n_cols=512)
    row %= atlas.H
    section = atlas.i0[row]
    state = np.zeros(13)
    blade = rotor.forward(state)[0][0]
    point = (blade[section, 8] + blade[section + 1, 8]) / 2
    normal = vertex_frames(blade)[0][section, 8]
    forward = -normal
    right = np.cross(forward, [0, 0, 1])
    right /= np.linalg.norm(right)
    extrinsic = np.eye(4)
    extrinsic[:3, :3] = [right, np.cross(forward, right), forward]
    extrinsic[:3, 3] = -extrinsic[:3, :3] @ (point + 9 * normal)
    cam = Camera('A', 128, 96, [[95, 0, 63.5], [0, 95, 47.5], [0, 0, 1]], extrinsic)
    image = np.full((cam.H, cam.W), 120, np.uint8)
    seen = np.zeros((3, 40), bool)
    seen[0, section:section + 2] = True
    views = texture.frame_views(rotor, atlas, [cam], [image], [np.full_like(image, 255)],
                                state, seen, 0., 0., rotor.tpl.faces())
    (name, b, rows, gray, weight, span, chord), = views
    assert (name, b, rows) == ('A', 0, slice(row, row + 1))
    assert (weight > 0).any()
    assert np.all(np.isfinite(span[weight > 0]) & (span[weight > 0] > 0))
    full = texture.frame_views(rotor, atlas, [cam], [image], [np.full_like(image, 255)],
                               state, np.ones_like(seen), 0., 0., rotor.tpl.faces())
    reference = next(view for view in full if view[1] == b)
    np.testing.assert_allclose(span, reference[5][rows], equal_nan=True)


@pytest.mark.parametrize('axis,step', [(1, .2), (1, .08), (0, .8)])
def test_registration_stays_inside_physical_range(axis, step):
    height, width = 32, 64
    atlas = SimpleNamespace(dr=step if axis == 0 else .1, W=width,
                            perim_rows=np.full(height, width * (step if axis == 1 else .02)))
    value = np.random.default_rng(12).normal(size=(height, width)).astype(np.float32)
    value = gaussian_filter1d(value, 1.5, axis=axis, mode='wrap')
    weight = np.ones_like(value)
    ref = np.roll(value, 1, axis=axis)
    dy, dx, _ = texture.register(value, weight, ref, weight > 0, atlas, slice(0, height))
    assert abs(dy) * atlas.dr <= texture.REG_RANGE_M[0]
    assert abs(dx) * atlas.perim_rows.max() / width <= texture.REG_RANGE_M[1]


def test_registration_checks_each_observed_rows_circumference():
    height, width = 32, 64
    step = np.full(height, .02)
    step[0] = .07
    atlas = SimpleNamespace(dr=.6, W=width, perim_rows=width * step)
    value = np.random.default_rng(12).normal(size=(height, width)).astype(np.float32)
    weight = np.ones_like(value)
    ref = np.roll(value, 1, axis=1)
    assert texture.register(value, weight, ref, weight > 0, atlas, slice(0, height))[:2] == (0, 0)
    weight[0] = 0.
    assert texture.register(value, weight, ref, weight > 0, atlas, slice(0, height))[:2] == (0, 1)


def output_fixture(tip=63.):
    rotor = Rotor(TurbineConfig(tip_radius_m=tip, n_sections=8, n_ring=8))
    atlas = Atlas(rotor.tpl, dr=.5, n_cols=16)
    acc = texture.Accum(atlas)
    acc.input_contract = {}
    return rotor, atlas, acc


@pytest.mark.parametrize('kind', ['tex', 'raw', 'res'])
def test_png_failure_stops_publication(tmp_path, kind):
    rotor, atlas, acc = output_fixture()
    target = tmp_path / ('blade2_' + kind + '.png')
    target.mkdir()
    with pytest.raises(OSError) as error:
        texture.write_outputs(tmp_path, atlas, acc, rotor, [], fusion_args(tmp_path))
    assert str(target) in str(error.value)
    assert not (tmp_path / 'texture.json').exists()
    assert not (tmp_path / 'texture_data.npz').exists()


def test_failed_png_encoder_preserves_published_texture(tmp_path, monkeypatch):
    rotor, atlas, acc = output_fixture()
    args = fusion_args(tmp_path)
    texture.write_outputs(tmp_path, atlas, acc, rotor, [], args)
    published = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    values = np.ones_like(atlas.c_grid, dtype=np.float32)
    acc.add(0, slice(0, atlas.H), values, values, values, values, values)
    write_png = cv2.imwrite
    def fail_second_blade(path, pixels):
        return False if Path(path).name == 'blade2_raw.png' else write_png(path, pixels)
    monkeypatch.setattr(cv2, 'imwrite', fail_second_blade)
    with pytest.raises(OSError) as error:
        texture.write_outputs(tmp_path, atlas, acc, rotor, [], args)
    assert str(tmp_path / 'blade2_raw.png') in str(error.value)
    assert published == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_required_png_failure_exits_texture_cli(tmp_path):
    bundle(tmp_path, frames=(7,))
    recon = tmp_path / 'recon.json'
    recon.write_text(json.dumps(reconstruction(InputSequence(tmp_path))))
    output = tmp_path / 'texture'
    target = output / 'blade2_tex.png'
    target.mkdir(parents=True)
    run = subprocess.run([sys.executable, '-B', texture.__file__, '--data', str(tmp_path),
                          '--recon', str(recon), '--out', str(output), '--atlas-dr', '1',
                          '--atlas-cols', '8'], capture_output=True, text=True)
    assert run.returncode != 0
    assert str(target) in run.stderr
    assert '完成，用时' not in run.stdout and not (output / 'texture.json').exists()


def test_coverage_bands_include_partial_tip_and_denominators(tmp_path):
    rotor, atlas, acc = output_fixture(tip=91.3)
    mask = (atlas.r_rows[:, None] >= 65.) & (atlas.c_grid > 0)
    values = np.ones_like(atlas.c_grid, dtype=np.float32)
    acc.add(0, slice(0, atlas.H), values, values, mask.astype(np.float32), values, values)
    texture.write_outputs(tmp_path, atlas, acc, rotor, [], fusion_args(tmp_path))
    bands = json.loads((tmp_path / 'texture.json').read_text())['blades'][0]['bands']
    assert bands[-1]['r_m'] == [90, atlas.r1]
    assert bands[0]['r_m'][0] == atlas.r0
    assert sum(b['observed_suction_texels'] for b in bands) == int(mask.sum())
    for band in bands:
        lo, hi = band['r_m']
        rows = (atlas.r_rows >= lo) & (atlas.r_rows < hi)
        assert band['total_suction_texels'] == np.count_nonzero(atlas.c_grid[rows] > 0)
        assert band['observed_suction_texels'] == np.count_nonzero(mask[rows])
