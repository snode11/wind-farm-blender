"""Texture scores require matching fusion evidence and physical defect support."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np
import pytest

from atlas import Atlas
import eval_texture
from model import N_STATE, Rotor, TurbineConfig


class EvaluationCase:
    def __init__(self, root, n_cols=128):
        self.root = root
        cfg = TurbineConfig()
        self.atlas = Atlas(Rotor(cfg).tpl, dr=0.1, n_cols=n_cols)
        self.defect = {'id': 'D5', 'name': 'Erosion', 'blade': 0, 'r': 60.5, 'c': 0.0,
                       'span': 4.0, 'chord': 0.16, 'albedo': 0.55, 'type': 'erosion'}
        ids = [7, 19, 42]
        frames = [{'frame': i, 't': i / 10, 'state': [0.0] * N_STATE} for i in ids]
        self.truth = {'turbine': cfg.to_dict(), 'atlas': self.atlas.meta(),
                      'frames': deepcopy(frames), 'defects': [self.defect]}
        for row in frames:
            row.update(reconstruction_valid=True, observed_sections=[[1] * cfg.n_sections] * 3)
        self.recon = {'turbine': cfg.to_dict(), 'frames': frames}
        contributors = [{'frame': row['frame'], 't': row['t']} for row in frames]
        self.texture = {'atlas': self.atlas.meta(), 'fusion_frames': contributors}
        self.has = np.zeros((3, self.atlas.H, self.atlas.W), bool)
        self.has[0] = True
        self.res_span = np.full(self.has.shape, 0.02, np.float32)
        self.albedo = np.full(self.has.shape, 0.95, np.float32)
        self.albedo[0, self.core()] = 0.55
        self.height = np.zeros_like(self.albedo)

    def core(self):
        d = self.defect
        return ((np.abs(self.atlas.r_rows[:, None] - d['r']) <= d['span'] / 2) &
                (np.abs(self.atlas.c_grid - d['c']) <= d['chord'] / 2))

    def write(self):
        for name, data in (('recon', self.recon), ('truth', self.truth), ('texture', self.texture)):
            (self.root / (name + '.json')).write_text(json.dumps(data), encoding='utf-8')
        np.savez(self.root / 'truth_texture.npz', albedo=self.albedo, height=self.height)
        np.savez(self.root / 'texture_data.npz', has=self.has, val=self.albedo / 0.95,
                 res_s=np.where(self.has, self.res_span, np.nan))
        return ['--recon', str(self.root / 'recon.json'), '--truth', str(self.root / 'truth.json'),
                '--truth-tex', str(self.root / 'truth_texture.npz'), '--tex', str(self.root)]

    def result(self):
        return json.loads((self.root / 'eval_texture.json').read_text(encoding='utf-8'))

    def evaluate(self, monkeypatch):
        monkeypatch.setattr(sys, 'argv', ['eval_texture.py', *self.write()])
        eval_texture.main()
        return self.result()


@pytest.fixture
def case(tmp_path):
    return EvaluationCase(tmp_path)


@pytest.mark.parametrize('excluded', ['not_fused', 'rejected', 'no_observed_sections', 'prior_prediction'])
def test_only_eligible_fusion_frames_determine_blade(case, monkeypatch, excluded):
    middle = case.recon['frames'][1]
    middle['state'][0] = 120
    if excluded == 'not_fused':
        del case.texture['fusion_frames'][1]
    elif excluded == 'rejected':
        middle['reconstruction_valid'] = False
    elif excluded == 'no_observed_sections':
        middle['observed_sections'] = np.zeros_like(middle['observed_sections']).tolist()
    else:
        middle['reconstruction_status'] = 'prior_prediction'
    score = case.evaluate(monkeypatch)
    assert score['blade_shift'] == 0
    assert score['defects'][0]['blade_recon'] == 1
    assert score['defects'][0]['cover'] == 1.0
    assert [row['frame'] for row in score['mapping_frames']] == [7, 42]


@pytest.mark.parametrize('reason', ['missing_fusion', 'empty_fusion', 'wrong_truth_time', 'wrong_fusion_time',
                                    'duplicate_truth', 'duplicate_recon', 'duplicate_fusion', 'missing_truth',
                                    'invalid_time', 'invalid_frame_id', 'ambiguous_angle', 'conflicting_shifts'])
def test_unproven_or_conflicting_blade_mapping_withholds_scores(case, monkeypatch, reason):
    contributors = case.texture['fusion_frames']
    if reason != 'conflicting_shifts':
        contributors[:] = contributors[:1]
    if reason in ('missing_fusion', 'empty_fusion'):
        case.texture.update(input_contract={'frames': deepcopy(contributors)}, registration=deepcopy(contributors))
        if reason == 'missing_fusion':
            del case.texture['fusion_frames']
        else:
            contributors.clear()
    elif reason == 'wrong_truth_time':
        case.truth['frames'][0]['t'] += 100
    elif reason == 'wrong_fusion_time':
        contributors[0]['t'] += 100
    elif reason == 'duplicate_truth':
        case.truth['frames'].append(deepcopy(case.truth['frames'][0]))
    elif reason == 'duplicate_recon':
        case.recon['frames'].append(deepcopy(case.recon['frames'][0]))
    elif reason == 'duplicate_fusion':
        contributors.append(deepcopy(contributors[0]))
    elif reason == 'missing_truth':
        del case.truth['frames'][0]
    elif reason == 'invalid_time':
        case.truth['frames'][0]['t'] = None
    elif reason == 'invalid_frame_id':
        contributors[0]['frame'] = 7.0
    elif reason == 'ambiguous_angle':
        case.recon['frames'][0]['state'][0] = 60
    else:
        case.recon['frames'][-1]['state'][0] = -120
    score = case.evaluate(monkeypatch)
    assert score['blade_shift'] is None
    assert score['mapping_status'] == 'unmapped'
    if reason == 'missing_fusion':
        assert score['mapping_reason'] == 'fusion_frames_not_recorded'
    if reason == 'conflicting_shifts':
        assert score['mapping_reason'] == 'conflicting_fusion_shifts'
        assert [row['shift'] for row in score['mapping_frames']] == [0, 0, 2]
    d = score['defects'][0]
    assert (d['id'], d['blade_true'], d['total_core_texels']) == ('D5', 1, int(case.core().sum()))
    for key in ('blade_recon', 'cover', 'observed_core_texels', 'contrast_keep',
                'err_span_m', 'err_chord_m', 'res_span_cm'):
        assert d[key] is None, key


def test_consistent_nonzero_shift_uses_unique_matching_pairs(case, monkeypatch):
    for f, t in zip(case.recon['frames'], case.truth['frames']):
        t['state'][0] = 340
        f['state'][0] = 100
    case.truth['frames'][1]['t'] += 100
    case.truth['frames'][1]['state'][0] = 100
    del case.truth['frames'][-1]['t']
    score = case.evaluate(monkeypatch)
    assert score['blade_shift'] == 1
    assert [row['frame'] for row in score['mapping_frames']] == [7, 42]
    assert score['defects'][0]['blade_recon'] == 3
    assert score['defects'][0]['cover'] == 0.0


def test_coverage_counts_entire_physical_erosion_core(case, monkeypatch):
    case.has[0] = np.abs(case.atlas.r_rows[:, None] - 60.5) <= 1.1
    core = case.core()
    observed = int((case.has[0] & core).sum())
    expected = int(core.sum())
    assert 0 < observed < expected
    d = case.evaluate(monkeypatch)['defects'][0]
    assert d['cover'] == round(observed / expected, 3)
    assert (d['observed_core_texels'], d['total_core_texels']) == (observed, expected)
    assert (d['err_span_m'], d['err_chord_m']) == (0.0, 0.0)


def test_thin_defect_counts_only_texels_with_centres_in_its_dimensions(case, monkeypatch):
    row, col = case.atlas.H - 3, case.atlas.W // 2
    case.defect.update(r=float(case.atlas.r_rows[row]), c=float(case.atlas.c_grid[row, col]),
                       span=0.015, chord=0.012)
    case.has[:] = False
    case.has[0, row, col] = True
    assert case.core().sum() == 1
    d = case.evaluate(monkeypatch)['defects'][0]
    assert (d['cover'], d['observed_core_texels'], d['total_core_texels']) == (1.0, 1, 1)


def test_core_without_a_texel_centre_has_no_coverage_estimate(case, monkeypatch):
    case.defect.update(r=57.0, span=0.015)
    assert not case.core().any()
    d = case.evaluate(monkeypatch)['defects'][0]
    assert d['cover'] is None
    assert (d['observed_core_texels'], d['total_core_texels']) == (0, 0)


@pytest.mark.parametrize('radial_offset', [0.0, 0.02])
def test_local_metrics_keep_their_support_and_centroid_requires_full_coverage(case, monkeypatch, radial_offset):
    row, col = case.atlas.H - 3, case.atlas.W // 2
    model_r, model_c = float(case.atlas.r_rows[row]), float(case.atlas.c_grid[row, col])
    case.defect.update(r=model_r + radial_offset, c=model_c, span=0.015, chord=0.012)
    local = ((np.abs(case.atlas.r_rows[:, None] - case.defect['r']) <= 0.025) &
             (np.abs(case.atlas.c_grid - model_c) <= 0.025))
    assert local.sum() == 3
    case.albedo.fill(0.95)
    case.albedo[0, local] = 0.55
    case.has[0, row, col] = False
    case.res_span[0, local] = 0.06
    d = case.evaluate(monkeypatch)['defects'][0]
    assert d['contrast_keep'] == round(2 / 3, 3)
    assert d['res_span_cm'] == 6.0
    assert (d['err_span_m'], d['err_chord_m']) == (None, None)
    total = 1 if radial_offset == 0.0 else 0
    assert (d['observed_core_texels'], d['total_core_texels']) == (0, total)
    assert d['cover'] == (0.0 if total else None)


@pytest.mark.parametrize(('count', 'mapped', 'n_cols'),
                         [(1, True, 128), (0, True, 128), (1, False, 128), (2, True, 128), (1, True, 2)])
def test_requested_figure_is_decodable_for_each_defect_count(tmp_path, count, mapped, n_cols, tmp_path_factory):
    case = EvaluationCase(tmp_path, n_cols=n_cols)
    if n_cols == 2:
        case.defect['type'] = 'bump'
        case.height[0, :, 1] = 0.02
        assert len(eval_texture.window(case.atlas, case.defect['r'], case.defect['c'])[1]) == 1
    case.truth['defects'] = [dict(case.defect, id=f'D{i}') for i in range(count)]
    if not mapped:
        del case.texture['fusion_frames']
    image = case.root / 'comparison.png'
    env = dict(os.environ, MPLCONFIGDIR=str(tmp_path_factory.getbasetemp() / 'mpl-cache'), MPLBACKEND='Agg',
               XDG_CACHE_HOME=str(case.root / 'cache'), TMPDIR=str(case.root), PYTHONDONTWRITEBYTECODE='1')
    run = subprocess.run([sys.executable, '-B', str(Path(eval_texture.__file__)), *case.write(), '--fig', str(image)],
                         env=env, text=True, capture_output=True)
    assert run.returncode == 0, run.stderr
    assert len(case.result()['defects']) == count
    assert image.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    pixels = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
    assert pixels is not None and int(pixels.max()) > int(pixels.min())
