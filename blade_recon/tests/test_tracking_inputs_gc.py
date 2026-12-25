"""Fit track input identity, independent occupancy and original RGB support."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from input_adapter import InputSequence
import material_tracks
from model import STATE_NAMES
import surface_tracks
from test_input_recon import bundle
from test_surface_tracks import image, record


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding='utf-8')


def read_records(sequence):
    return [sequence.read() for _ in range(sequence.count)]


def seed_from(sequence, records):
    return {
        'turbine': sequence.cfg.to_dict(), 'state_names': STATE_NAMES,
        'input_access_log': deepcopy(sequence.access_log),
        'frames': [{
            'frame': r.frame, 't': r.t, 'state': [0.] * len(STATE_NAMES),
            'reconstruction_valid': True, 'solver': {'success': True},
            'cameras': [{
                'name': cam.name, 'W': cam.W, 'H': cam.H, 'K': cam.K.tolist(),
                'T_cv_from_model': np.vstack([np.column_stack((cam.R, cam.t)), [0, 0, 0, 1]]).tolist(),
            } for cam in r.cameras],
        } for r in records],
    }


def seed_files(root, legacy=False):
    sequence = InputSequence(root)
    records = read_records(sequence)
    seed = seed_from(sequence, records)
    if legacy:
        for access in seed['input_access_log']:
            access.pop('frame', None)
            access.pop('camera', None)
    write_json(root / 'seed.json', seed)
    first = records[0]
    rgb = next(a for a in sequence.access_log if a['role'] == 'RGB')
    anchor = {'frame': first.frame, 't': first.t, 'camera': first.cameras[0].name,
              'rgb_sha256': rgb['sha256'], 'uv': [8., 6.]}
    write_json(root / 'anchors.json', {
        'schema': 'blade-texture-geometry.v1', 'pixel_coordinates': 'original_image_pixel_centers',
        'tracks': [{'id': 'A_anchor', 'anchor': anchor, 'observations': [
            dict(anchor, uv=None, accept=False, known=False, status='UNKNOWN_OR_UNMEASURED_RGB_DOMAIN'),
        ]}],
    })
    sequence.close()
    return root / 'seed.json', root / 'anchors.json'


def shared_bundle(root):
    manifest = bundle(root, frames=(7, 19))
    shared_mask = manifest['frames'][0]['cameras'][0]['mask']
    for frame in manifest['frames']:
        cam = frame['cameras'][0]
        cam['mask'] = shared_mask
        frame['cameras'].append(dict(deepcopy(cam), name='B'))
    write_json(root / 'input_bundle.json', manifest)
    return manifest


def annotated_bundle(root, annotations='ann.json', camera_alias='', region_alias=''):
    manifest = bundle(root, frames=(7, 19))
    cam = manifest['frames'][0]['cameras'][0]
    rgb = cam['rgb']
    cam['rgb'] = camera_alias + rgb
    assert cv2.imwrite(str(root / cam['mask']), np.full((12, 16), 255, np.uint8))
    manifest['annotations'] = annotations
    write_json(root / 'input_bundle.json', manifest)
    region = {'kind': 'unknown_contour', 'frame': 7, 't': .7, 'camera': 'A',
              'source_rgb': region_alias + rgb,
              'source_rgb_sha256': hashlib.sha256((root / rgb).read_bytes()).hexdigest(),
              'polygon_xy': [[7, 5], [9, 5], [9, 6], [7, 6]], 'reason': 'unknown RGB'}
    ann = {'schema': 'blade-surface-annotations.v1', 'author': 'test', 'method': 'manual',
           'source': 'declared_RGB', 'pixel_coordinates': 'original_image_pixel_centers',
           'tracks': [], 'regions': [region]}
    write_json(root / annotations, ann)
    return manifest, ann


@pytest.mark.parametrize('tracker', ['surface', 'material'])
@pytest.mark.parametrize('scope', ['bundle', 'late_frame', 'late_camera'])
def test_nonfit_tracking_plan_is_rejected_before_pixel_access(tmp_path, monkeypatch, tracker, scope):
    manifest = bundle(tmp_path, frames=(7, 19))
    target = {'bundle': manifest, 'late_frame': manifest['frames'][1],
              'late_camera': manifest['frames'][1]['cameras'][0]}[scope]
    target['split'] = 'heldout'
    write_json(tmp_path / 'input_bundle.json', manifest)
    read_bytes = Path.read_bytes

    def manifest_bytes_only(path):
        if path.suffix == '.png':
            pytest.fail(f'{tracker} read image bytes before rejecting the {scope} split: {path.name}')
        return read_bytes(path)

    monkeypatch.setattr(Path, 'read_bytes', manifest_bytes_only)
    monkeypatch.setattr(cv2, 'imread', lambda *args: pytest.fail('decoded an image before split rejection'))
    monkeypatch.setattr(cv2, 'imdecode', lambda *args: pytest.fail('decoded an image before split rejection'))
    with pytest.raises(ValueError, match='non-fit|heldout'):
        if tracker == 'surface':
            surface_tracks.prepare(tmp_path / 'input_bundle.json', ['A'], tmp_path / 'tracking')
        else:
            material_tracks.prepare(tmp_path, tmp_path / 'seed.json', tmp_path / 'anchors.json', tmp_path / 'tracking')
    assert not (tmp_path / 'tracking').exists()


@pytest.mark.parametrize('selected', [None, [19]], ids=['full', 'selected'])
def test_access_log_binds_every_shared_reference_to_its_frame_and_camera(tmp_path, selected):
    manifest = shared_bundle(tmp_path)
    sequence = InputSequence(tmp_path, selected_frames=selected)
    expected = [(f['frame'], c['name'], role, c[field]) for f in manifest['frames']
                if selected is None or f['frame'] in selected for c in f['cameras']
                for field, role in [('rgb', 'RGB'), ('mask', 'RGB_derived_mask')]]
    logged = [a for a in sequence.access_log if a['role'] in ('RGB', 'RGB_derived_mask')]
    assert [(a.get('frame'), a.get('camera'), a['role'], a['path']) for a in logged] == expected
    for a in logged:
        content = (tmp_path / a['path']).read_bytes()
        assert (a['sha256'], a['bytes']) == (hashlib.sha256(content).hexdigest(), len(content))


@pytest.mark.parametrize('legacy', [False, True], ids=['scoped', 'legacy'])
def test_material_prepare_accepts_shared_hashed_references(tmp_path, legacy):
    shared_bundle(tmp_path)
    seed, anchors = seed_files(tmp_path, legacy=legacy)
    summary = material_tracks.prepare(tmp_path, seed, anchors, tmp_path / 'tracking')
    assert summary['planned_tracks'] == 1 and summary['planned_observations'] == 4
    log = json.loads((tmp_path / 'tracking' / 'tracks.json').read_text())['provenance']['access_log']
    assert [(a['frame'], a['camera']) for a in log if a['role'] == 'RGB_derived_mask'] == [
        (7, 'A'), (7, 'B'), (19, 'A'), (19, 'B')]


def test_seed_rejects_reassigned_reference_even_if_file_inventory_matches(tmp_path):
    manifest = bundle(tmp_path, frames=(7, 19))
    sequence = InputSequence(tmp_path)
    records = read_records(sequence)
    seed = seed_from(sequence, records)
    for frame in manifest['frames']:
        cam = frame['cameras'][0]
        for access in seed['input_access_log']:
            if access['path'] in (cam['rgb'], cam['mask']):
                access.update(frame=frame['frame'], camera=cam['name'])
    wrong = next(a for a in seed['input_access_log'] if a['role'] == 'RGB')
    wrong['frame'] = 19
    with pytest.raises(ValueError, match='reference|identity'):
        material_tracks.validate_seed(seed, sequence, records)


def test_legacy_shared_counts_must_agree_with_manifest_even_if_both_logs_match(tmp_path):
    manifest = bundle(tmp_path, frames=(7, 19))
    manifest['frames'][1]['cameras'][0]['mask'] = manifest['frames'][0]['cameras'][0]['mask']
    write_json(tmp_path / 'input_bundle.json', manifest)
    sequence = InputSequence(tmp_path)
    records = read_records(sequence)
    masks = [a for a in sequence.access_log if a['role'] == 'RGB_derived_mask']
    sequence.access_log.remove(masks[-1])
    for access in sequence.access_log:
        access.pop('frame', None)
        access.pop('camera', None)
    seed = seed_from(sequence, records)
    with pytest.raises(ValueError, match='reference|manifest'):
        material_tracks.validate_seed(seed, sequence, records)


@pytest.mark.parametrize('annotations,camera_alias,region_alias', [
    ('./ann.json', '', ''), ('ann.json', './', './'), ('./ann.json', 'A/../', './'),
], ids=['annotation', 'rgb', 'equivalent_spellings'])
def test_unknown_contour_aliases_match_for_full_and_selected_frames(tmp_path, annotations, camera_alias, region_alias):
    manifest, _ = annotated_bundle(tmp_path, annotations, camera_alias, region_alias)
    rgb = manifest['frames'][0]['cameras'][0]['rgb']
    annotation_bytes = (tmp_path / annotations).read_bytes()
    for selected in [None, [7]]:
        sequence = InputSequence(tmp_path, selected_frames=selected)
        known = sequence.read().known_contours[0]
        assert (~known).sum() == 6 and not known[6, 8]
        assert sequence.bundle.manifest['annotations'] == annotations
        assert sequence.bundle.manifest['frames'][0]['cameras'][0]['rgb'] == rgb
        assert any(a['path'] == rgb and a['role'] == 'RGB' for a in sequence.access_log)
        assert any(a['path'] == annotations and a['sha256'] == hashlib.sha256(annotation_bytes).hexdigest()
                   for a in sequence.access_log)
    assert (tmp_path / annotations).read_bytes() == annotation_bytes


def test_surface_prepare_uses_fit_declaration_and_alias_matched_rgb_digest(tmp_path):
    manifest, _ = annotated_bundle(tmp_path, './ann.json', 'A/../', './')
    manifest['split'] = 'fit'
    manifest_path = tmp_path / 'input_bundle.json'
    write_json(manifest_path, manifest)
    output = tmp_path / 'tracking'
    surface_tracks.prepare(manifest_path, ['A'], output)
    result = json.loads((output / 'tracks.json').read_text())
    assert result['provenance']['heldout_RGB_read'] is False
    assert result['unknown_domain_audit'][0]['unknown_overlap_with_occupancy_pixels'] == 6
    accesses = [a for a in result['provenance']['access_log'] if a['role'] == 'RGB']
    assert [(a['frame'], a['camera']) for a in accesses] == [(7, 'A'), (19, 'A')]
    for access in accesses:
        assert access['sha256'] == hashlib.sha256(Path(access['path']).read_bytes()).hexdigest()


@pytest.mark.parametrize('change', ['wrong_path_same_bytes', 'wrong_digest'])
def test_unknown_contour_rejects_other_resource_or_digest_after_selection(tmp_path, change):
    manifest, ann = annotated_bundle(tmp_path, camera_alias='./', region_alias='./')
    cam = manifest['frames'][0]['cameras'][0]
    region = ann['regions'][0]
    if change == 'wrong_path_same_bytes':
        (tmp_path / 'other.png').write_bytes((tmp_path / cam['rgb']).read_bytes())
        region['source_rgb'] = 'other.png'
    else:
        region['source_rgb_sha256'] = '0' * 64
    write_json(tmp_path / manifest['annotations'], ann)
    with pytest.raises(ValueError, match='RGB identity/hash mismatch'):
        InputSequence(tmp_path, selected_frames=[7])


def test_selected_rgb_decode_must_match_the_hashed_source_bytes(tmp_path, monkeypatch):
    manifest, _ = annotated_bundle(tmp_path, './ann.json', './', './')
    rgb_path = (tmp_path / manifest['frames'][0]['cameras'][0]['rgb']).resolve()
    link = Path.hardlink_to

    def materialize(dest, src):
        if src == rgb_path:
            assert cv2.imwrite(str(dest), np.full((12, 16, 3), 211, np.uint8))
        else:
            link(dest, src)

    monkeypatch.setattr(Path, 'hardlink_to', materialize)
    with pytest.raises(ValueError, match='hash|digest'):
        InputSequence(tmp_path, selected_frames=[7])


def test_material_diagnostics_keep_raw_occupancy_under_unknown_contours(tmp_path, monkeypatch):
    annotated_bundle(tmp_path)
    seed, anchors = seed_files(tmp_path)
    inspected = []
    track_fixed_anchors = material_tracks.track_fixed_anchors

    def inspect_rows(original, rows, vertices, faces, config):
        row = rows[0]
        pixel = (8, 6)
        blade = int(row['estimated_blade'][6, 8])
        diagnostic = material_tracks._raw_halo_diagnostic(row, blade, pixel)
        inspected.extend(f for f in diagnostic['raw_failed_pixels'] if f['raw_original_pixel_xy'] == [8, 6])
        return track_fixed_anchors(original, rows, vertices, faces, config)

    monkeypatch.setattr(material_tracks, 'track_fixed_anchors', inspect_rows)
    material_tracks.prepare(tmp_path, seed, anchors, tmp_path / 'tracking')
    assert len(inspected) == 1
    assert inspected[0]['failed_checks'] == ['RAW_KNOWN_FALSE']
    assert inspected[0]['occupancy'] and not inspected[0]['known']
    record = InputSequence(tmp_path).read()
    assert record.raw_masks[0][6, 8] == 255 and record.masks[0][6, 8] == 0
    assert record.masks[0][1, 1] == record.raw_masks[0][1, 1] == 255


@pytest.mark.parametrize('domain', ['known', 'occupancy'])
def test_surface_descriptor_checks_blur_and_subpixel_raw_footprint(domain):
    base = image()
    modified = base.copy()
    modified[92:105, 126] = 0
    config = surface_tracks.TrackConfig(affine_rgb_seed=False)
    controls, _ = surface_tracks.track_sequence([record(1, base), record(2, base)], config)
    anchor = np.array([112.3832, 98.3832])
    control = min(controls, key=lambda t: np.linalg.norm(np.asarray(t['anchor']['uv']) - anchor))
    p = np.array(control['anchor']['uv'])
    np.testing.assert_allclose(p, anchor, atol=.001)
    assert all(obs['accept'] for obs in control['observations'])
    patches = [surface_tracks._patch(surface_tracks._gray(rgb, config), p, config.descriptor_size_px)
               for rgb in (base, modified)]
    assert np.max(np.abs(patches[1] - patches[0])) > 0
    for frame in (base, modified):
        rows = [record(1, base), record(2, frame), record(3, base)]
        rows[1][domain][92:105, 126] = False
        tracks, _ = surface_tracks.track_sequence(rows, config)
        obs = next(t for t in tracks if t['id'] == control['id'])['observations']
        assert obs[0]['accept']
        assert obs[1]['status'] == 'UNKNOWN_OR_UNMEASURED_RGB_DOMAIN'
        assert not obs[1]['known'] and obs[1]['uv'] is None
        assert obs[2]['status'] == 'IDENTITY_TERMINATED'


def test_surface_affine_reference_uses_raw_blur_halo_before_warp(monkeypatch):
    original = image()
    angle = np.deg2rad(45.)
    linear = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    center = np.array([110., 80.])
    affine = np.eye(3)
    affine[:2] = np.column_stack((linear, center - linear @ center))
    target = cv2.warpAffine(original, affine[:2], (220, 160), borderValue=(160, 160, 160))
    known = np.ones((160, 220), bool)
    known[98, 131] = False
    monkeypatch.setattr(surface_tracks, '_affine_seed', lambda *a, **kw: (affine, {'status': 'fixed affine'}))
    tracks, _ = surface_tracks.track_sequence([record(1, original, known), record(2, target)])
    track = min(tracks, key=lambda t: np.linalg.norm(np.asarray(t['anchor']['uv']) - [112.3832, 98.3832]))
    np.testing.assert_allclose(track['anchor']['uv'], [112.3832, 98.3832], atol=.001)
    projected = (affine @ np.r_[track['anchor']['uv'], 1.])[:2]
    unfiltered_support = cv2.warpAffine(known.astype(np.float32), affine[:2], (220, 160))
    assert surface_tracks._patch(unfiltered_support, projected, 25).min() == 1
    anchor, observed = track['observations']
    assert anchor['accept'] and observed['known']
    assert not observed['quality']['reference_descriptor_known'] and observed['uv'] is None
    assert observed['status'] == 'UNKNOWN_OR_UNMEASURED_ANCHOR_RGB_DOMAIN'


@pytest.mark.parametrize('sigma,width', [(0.8, 5), (1.0, 7), (1.5, 11)],
                         ids=['default', 'sigma_1', 'sigma_1_5'])
def test_surface_gray_matches_opencv_uint8_auto_blur_and_records_kernel(tmp_path, sigma, width):
    config = surface_tracks.TrackConfig(gray_sigma_px=sigma)
    rgb = np.random.default_rng(403).integers(0, 256, (96, 112, 3), dtype=np.uint8)
    original = cv2.GaussianBlur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (0, 0), sigma)
    np.testing.assert_array_equal(surface_tracks._gray(rgb, config), original)
    bundle(tmp_path, frames=(7,))
    output = tmp_path / 'tracking'
    surface_tracks.prepare(tmp_path / 'input_bundle.json', ['A'], output, config)
    protocol = json.loads((output / 'protocol.json').read_text())
    assert protocol['gray_blur_kernel_px'] == width and protocol['gray_raw_support_halo_px'] == width // 2


def test_surface_descriptor_checks_larger_nondefault_sigma_footprint():
    rgb = image()
    config = surface_tracks.TrackConfig(gray_sigma_px=1.5, affine_rgb_seed=False)
    controls, _ = surface_tracks.track_sequence([record(1, rgb), record(2, rgb)], config)
    control = next(t for t in controls if all(o['accept'] for o in t['observations']))
    p = np.array(control['anchor']['uv'])
    x = int(np.ceil(p[0] + config.descriptor_size_px // 2)) + 4
    y = int(np.rint(p[1]))
    target = record(2, rgb)
    target['known'][y, x] = False
    tracks, _ = surface_tracks.track_sequence([record(1, rgb), target], config)
    observed = next(t for t in tracks if t['id'] == control['id'])['observations'][1]
    assert not observed['known'] and observed['status'] == 'UNKNOWN_OR_UNMEASURED_RGB_DOMAIN'
