"""Sub-pixel edge refinement and the optional second-flap prior: accuracy, rejection rules, CLI switches."""
from pathlib import Path
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

ALG = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ALG)); sys.path.insert(0, str(Path(__file__).resolve().parent))
import contour_refine as CR
import recon
from camera import build_rig
from model import Rotor, TurbineConfig
from synth import render
from test_startup_recon import make_case, run_traced


def band(top, bottom, size=(80, 120), slope=0.0, blade=60.0, sky=190.0, scale=16):
    """Horizontal blade between two sub-pixel edges, area-averaged from a fine grid."""
    H, W = size
    y = ((np.arange(H * scale) + 0.5) / scale - 0.5)[:, None]
    x = np.arange(W)[None]
    inside = (y > top + slope * x) & (y < bottom + slope * x)
    fine = np.where(inside, blade, sky).astype(np.float64)
    gray = fine.reshape(H, scale, W).mean(1)
    return np.round(gray).astype(np.uint8), (inside.reshape(H, scale, W).mean(1) > 0.5).astype(np.uint8) * 255


def contour(top, bottom, slope=0.0, n=30):
    """One predicted blade contour in the (3,S',2,2) layout; the other two are out of view."""
    x = np.linspace(20, 100, n)
    sil = np.full((3, n, 2, 2), np.nan)
    sil[0, :, 0] = np.stack([x, top + slope * x], 1)
    sil[0, :, 1] = np.stack([x, bottom + slope * x], 1)
    return sil


@pytest.mark.parametrize('blade,sky', [(60., 190.), (200., 90.)])
@pytest.mark.parametrize('slope', [0.0, 0.13])
def test_edges_are_located_within_an_eighth_of_a_pixel_for_either_polarity(blade, sky, slope):
    gray, mask = band(30.3, 46.8, slope=slope, blade=blade, sky=sky)
    predicted = contour(31.7, 45.1, slope=slope)            # 1.4 px 与 1.7 px 的预测误差
    edges = CR.measure_edges(gray, mask, predicted)
    assert len(edges.index) == 60
    line = np.where(edges.index % 2 == 0, 30.3, 46.8) + slope * edges.point[:, 0]
    # 面积采样的阶跃边经线性插值取半高点，水平边的理论误差最大约 0.086 px，斜边略大
    assert np.abs(edges.point[:, 1] - line).max() < 0.125
    # 法线由叶片指向背景：预测轮廓在真实边缘内侧时距离为负
    assert (edges.distance(predicted) < -1.0).all()


def test_overlap_low_contrast_unknown_area_and_border_give_no_edges():
    gray, mask = band(30.3, 46.8)
    predicted = contour(30.3, 46.8)
    behind = mask.copy(); behind[:30] = 255                 # 上缘外侧是另一片叶片
    assert (CR.measure_edges(gray, behind, predicted).index % 2 == 1).all()
    faint, faint_mask = band(30.3, 46.8, blade=180.)
    assert len(CR.measure_edges(faint, faint_mask, predicted).index) == 0
    known = np.ones(gray.shape, bool); known[:, :60] = False
    points = CR.measure_edges(gray, mask, predicted, known).point
    assert len(points) and points[:, 0].min() >= 60
    between = np.full((3, 5, 2, 2), np.nan)                 # x=59.75 的剖面会混入未知的第 59 列
    between[0, :, 0] = between[0, :, 1] = np.stack([np.linspace(59.75, 59.7501, 5), np.full(5, 30.3)], 1)
    between[0, :, 1, 1] = 46.8
    assert len(CR.measure_edges(gray, mask, between).index) == 10
    assert len(CR.measure_edges(gray, mask, between, known).index) == 0
    near_border, border_mask = band(3.0, 20.0)
    assert (CR.measure_edges(near_border, border_mask, contour(3.0, 20.0)).index % 2 == 1).all()
    with pytest.raises(ValueError, match='matching'):
        CR.measure_edges(gray, mask[:-1], predicted)


@pytest.fixture(scope='module')
def scene():
    rotor = Rotor(TurbineConfig())
    cams = [c.scaled(0.25) for c in build_rig(rotor, pitch_down_deg=45.)]
    state = np.array([170.0] + [2.0] * 3 + [3.4] * 3 + [0.1] * 3 + [0.0] * 3)
    light = np.array([0.3, -0.5, 0.8]) / np.linalg.norm([0.3, -0.5, 0.8])
    grays = []
    for cam in cams:                                        # 4 倍超采样后按面积平均，边缘有真实的灰度过渡
        fine, _ = render(cam.scaled(4.0), rotor, state, rotor.tpl.faces(), light, noise=0)
        grays.append(cv2.resize(fine, (cam.W, cam.H), interpolation=cv2.INTER_AREA))
    return rotor, cams, state, grays, [recon.Obs(recon.segment(g)) for g in grays]


def solved(scene):
    rotor, cams, state, grays, obs = scene
    fitter = recon.Fitter(rotor, cams)
    start = state + np.array([0.3] + [0.5] * 3 + [0.2] * 3 + [0.05] * 3 + [0.0] * 3)
    active = np.ones(13, bool); active[10:] = False
    return fitter, start, active, fitter.solve(obs, start, start, w_prior=0.2, active=active)


def test_refinement_reduces_visible_section_error_and_restores_the_fitter(scene):
    rotor, cams, state, grays, obs = scene
    fitter, start, active, coarse = solved(scene)
    (x, _, res), info = CR.EdgeRefiner().refine(fitter, obs, grays, coarse, start, 0.2, active, 60)
    assert info['accepted'] and info['reason'] is None and info['scale_px'] < CR.MAX_SCALE_PX
    seen = fitter.observed_sections(state, obs)
    truth = rotor.forward(state)[0]
    error = [np.linalg.norm(rotor.forward(s)[0] - truth, axis=-1).mean(-1)[seen].mean() for s in (coarse[0], x)]
    assert error[1] < error[0]
    assert fitter.edges is None


def test_unexplained_edges_keep_the_contour_solution_and_stay_in_the_history(scene, monkeypatch):
    _, _, _, grays, obs = scene
    fitter, start, active, coarse = solved(scene)
    refiner = CR.EdgeRefiner()
    monkeypatch.setattr(CR, 'MAX_SCALE_PX', 0.0)
    for expected in (1, 2):
        kept, info = refiner.refine(fitter, obs, grays, coarse, start, 0.2, active, 60)
        assert kept is coarse and info['reason'] == 'residual_scale' and not info['accepted']
        assert len(refiner.scales) == expected
    # 当前帧合格但近期中位数偏大时仍保留轮廓解
    monkeypatch.setattr(CR, 'MAX_SCALE_PX', 1.0)
    refiner.scales.extend([3.0] * CR.HISTORY)
    kept, info = refiner.refine(fitter, obs, grays, coarse, start, 0.2, active, 60)
    assert kept is coarse and info['scale_px'] < 1.0 < info['median_scale_px']


def test_missing_edges_failed_solve_and_rank_loss_keep_the_contour_solution(scene, monkeypatch):
    _, _, _, grays, obs = scene
    fitter, start, active, coarse = solved(scene)
    flat = [np.full_like(g, 128) for g in grays]
    kept, info = CR.EdgeRefiner().refine(fitter, obs, flat, coarse, start, 0.2, active, 60)
    assert kept is coarse and info['reason'] == 'too_few_edges' and info['edges'] == 0
    kept, info = CR.EdgeRefiner().refine(fitter, obs, grays, coarse, start, 0.2, active, 1)
    assert kept is coarse and info['reason'] == 'not_converged'
    project, calls = fitter.dense_silhouettes, []

    def lost_projection(state):
        calls.append(state)
        silhouettes = project(state)
        if len(calls) == 2:                                 # 第二次调用用于验收
            for sil in silhouettes:
                sil[:, ::3] = np.nan
        return silhouettes
    monkeypatch.setattr(fitter, 'dense_silhouettes', lost_projection)
    kept, info = CR.EdgeRefiner().refine(fitter, obs, grays, coarse, start, 0.2, active, 60)
    assert kept is coarse and info['reason'] == 'lost_edges' and len(calls) == 2
    monkeypatch.undo()
    real = fitter.solve

    def lower_rank(*args, **kwargs):
        x, std, res = real(*args, **kwargs)
        res.observation_rank = coarse[2].observation_rank - 1
        return x, std, res
    monkeypatch.setattr(fitter, 'solve', lower_rank)
    kept, info = CR.EdgeRefiner().refine(fitter, obs, grays, coarse, start, 0.2, active, 60)
    assert kept is coarse and info['reason'] == 'rank_loss'


def test_second_flap_prior_extrapolates_unseen_blades_only_when_enabled():
    xi, seen = np.linspace(0, 1, 40), np.zeros((3, 40), bool)
    enabled, default = recon.PhysPrior(flap2=True), recon.PhysPrior()
    motion = lambda psi: 0.1 + 0.15 * np.cos(np.radians(psi + 120 * np.arange(3)))
    for psi in np.arange(0.0, 1440.0, 7.26):
        state = np.zeros(13); state[0], state[4:7], state[10:13] = psi, 3.0, motion(psi)
        seen[:] = (np.cos(np.radians(psi + 120 * np.arange(3))) < -0.26)[:, None]   # 只在下半圈可见
        enabled.update(state, seen, xi); default.update(state, seen, xi)
    fitter = SimpleNamespace()
    enabled.apply(fitter, psi)
    assert np.abs(fitter.mu[10:13] - motion(psi)).max() < 0.02
    default.apply(fitter, psi)
    assert (fitter.mu[10:13] == recon.PRIOR_MU[10:13]).all() and (fitter.sig[10:13] == recon.PRIOR_SIG[10:13]).all()


@pytest.mark.parametrize('extra', [(), ('--fit-scale', '0.5'), ('--flap2-prior',), ('--drop-covered-contours',)])
def test_cli_switch_adds_diagnostics_only_when_enabled(tmp_path, extra):
    make_case(tmp_path / 'input', [(0, 0.0), (1, 0.1), (2, 0.2)], [False, True, True])
    plain, _ = run_traced(recon, tmp_path / 'input', tmp_path / 'plain', extra)
    refined, _ = run_traced(recon, tmp_path / 'input', tmp_path / 'refined', (*extra, '--refine-edges'))
    for payload in (plain, refined):
        assert payload['params']['tracking_max_nfev'] == 240
        assert payload['params'].get('drop_covered_contours', False) is ('--drop-covered-contours' in extra)
    assert 'edge_refinement' not in plain['params']
    assert all('edge_refinement' not in f for f in plain['frames'])
    assert refined['params']['edge_refinement'] == CR.PARAMS
    assert ('flap2_prior_std_m' in plain['params']) == ('--flap2-prior' in extra)
    assert refined['frames'][0]['edge_refinement'] is None  # 无图像的帧不精修
    for frame in refined['frames'][1:]:
        info = frame['edge_refinement']
        assert info['accepted'] == (info['reason'] is None)


def test_covered_contours_use_union_interior_only(monkeypatch):
    cam = recon.Camera('test', 40, 40, np.eye(3), np.eye(4))
    vertices = np.array([[[5, 5, 1], [30, 5, 1], [30, 30, 1], [5, 30, 1]]], float)
    faces = np.array([[0, 1, 2], [0, 2, 3]])
    sil = np.array([[[[5., 10.], [15., 10.]], [[5., 20.], [15., 20.]]],
                    [[[6., 10.], [7., 10.]], [[6., 20.], [7., 20.]]],
                    [[[-1., 10.], [32., 10.]], [[-1., 20.], [32., 20.]]]])
    monkeypatch.setattr(recon, "silhouettes", lambda *args, **kwargs: sil)
    weights = recon.contour_weights(None, cam, None, (vertices, None), faces)
    assert not weights.flags.writeable
    np.testing.assert_array_equal(weights.reshape(3, 5, 2),
                                  np.repeat([[[1, 0]], [[1, 0]], [[1, 1]]], 5, axis=1))


def test_covered_weights_are_local_to_each_solve_and_apply_after_refinement(monkeypatch):
    rotor = Rotor(TurbineConfig(n_sections=8, n_ring=12))
    cam = build_rig(rotor, back_m=150, down_m=0, W=192, H=192)[1]
    fitter = recon.Fitter(rotor, [cam])
    mask = np.zeros((192, 192), np.uint8)
    mask[60:100, 80:130] = 255
    obs = [recon.Obs(mask)]
    state = recon.PRIOR_MU.copy()
    state[1] = 100.
    clipped = np.clip(state, recon.LB, recon.UB)
    calls = []
    n = fitter.dense_silhouettes(clipped)[0].size // 2

    def weights(rotor, camera, x, geometry, faces):
        calls.append(x.copy())
        np.testing.assert_array_equal(geometry[0], rotor.forward(x)[0])
        return np.zeros(n)

    monkeypatch.setattr(recon, "contour_weights", weights)
    active = np.arange(13) == 0
    for refined in (False, True):
        if refined:
            fitter.edges = [SimpleNamespace(index=np.array([0]), distance=lambda sil: np.array([5.]))]
        fitter.drop_covered_contours = False
        baseline = fitter.solve(obs, state, state, max_nfev=1, active=active)[2].fun
        assert np.any(baseline[:n]) and len(calls) == int(refined)
        seen = fitter.observed_sections(clipped, obs)
        fitter.drop_covered_contours = True
        result = fitter.solve(obs, state, state, max_nfev=1, active=active)[2]
        assert len(calls) == int(refined) + 1
        np.testing.assert_array_equal(calls[-1], clipped)
        assert not result.fun[:n].any() and not result.jac[:n].any()
        np.testing.assert_array_equal(result.fun[n:], baseline[n:])
        np.testing.assert_array_equal(fitter.observed_sections(clipped, obs), seen)
        np.testing.assert_array_equal(fitter.residuals(clipped, obs, state, 1.), baseline)
        state[0] += 10.
        clipped = np.clip(state, recon.LB, recon.UB)
