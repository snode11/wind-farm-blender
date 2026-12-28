"""Contour-only joint fitting on synthetic projections, without experiment files."""
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camera import Camera
from model import N_STATE, STATE_NAMES, Rotor, TurbineConfig
from raster import rasterize
import recon
from window_surface_fit import WindowFitConfig, WindowSurfaceFitter
from scripts.reconstruction.refine_window import windows


def camera(rotor, side, cy):
    c, s = np.cos(side), np.sin(side)
    rotation = np.array([[-s, c, 0.], [0., 0., -1.], [-c, -s, 0.]])
    center = rotor.hub - 40. * rotation[2]
    transform = np.eye(4)
    transform[:3, :3] = rotation
    transform[:3, 3] = -rotation @ center
    return Camera(str(side), 520, 460, [[500., 0., 259.5], [0., 500., cy], [0., 0., 1.]], transform)


def scene(times, centers, sides=(.7,)):
    rotor = Rotor(TurbineConfig(n_sections=10, n_ring=16, tip_radius_m=15., hub_height_m=25.))
    states = np.tile(recon.PRIOR_MU, (len(times), 1))
    states[:, 0] = 358.137 + 10. * times
    states[:, 4] += 3. * times
    cameras, observations = [], []
    for state, cy in zip(states, centers, strict=True):
        cams = [camera(rotor, side, cy) for side in sides]
        vertices, _ = rotor.forward(state)
        masks = [rasterize(cam, vertices, rotor.tpl.faces()).fid >= 0 for cam in cams]
        cameras.append(cams)
        observations.append([recon.Obs(mask.astype(np.uint8) * 255, n_pts=40) for mask in masks])
    initial = states.copy()
    initial[:, 4] = states[0, 4]
    return rotor, cameras, observations, times, initial, states


def test_reentry_corrects_hidden_flap_and_whole_turns_preserve_solution():
    args = scene(np.arange(5) * .1, [230., -20., -20., -20., 230.], (.7, -.7))
    initial, target = args[-2:]
    cfg = WindowFitConfig(full_state=True)
    fitter = WindowSurfaceFitter(*args[:-1], cfg)
    assert fitter.active.tolist() == list(range(13))
    assert fitter.image_active[:, 4].tolist() == [True, False, False, False, True]
    assert all(any(o.has for o in frame) for frame in args[2])
    result = fitter.solve()
    assert result.solver['success']
    hidden = target[1:-1, 4]
    hold = np.linalg.norm(hidden - target[0, 4])
    assert np.linalg.norm(hidden - result.states[1:-1, 4]) < hold

    shifted = initial.copy()
    shifted[:, 0] += 3600.
    other = WindowSurfaceFitter(*args[:-2], shifted, cfg).solve()
    assert other.solver['success']
    other.states[:, 0] -= 3600.
    # Absolute tolerance in degrees for angles and metres for modal amplitudes.
    np.testing.assert_allclose(other.states, result.states, atol=1e-8, rtol=0.)


def test_grouped_jacobian_and_frozen_image_gates(monkeypatch):
    args = scene(np.array([0., .11, .24]), [230., 70., -20.])
    fitter = WindowSurfaceFitter(*args[:-1], WindowFitConfig(full_state=True))
    p = fitter.x0.copy()
    p[::N_STATE] = [.01, -.03, .02]
    p[4::N_STATE] += .17
    p[10::N_STATE] += .04
    assert fitter.image_active[1, 1] and not fitter.image_active[1, 4]
    assert not fitter.image_active[2, [1, 4, 7, 10]].any()
    calls = []
    image_rows = fitter._image_rows

    def record(x, column=None):
        calls.append(column)
        return image_rows(x, column)

    monkeypatch.setattr(fitter, '_image_rows', record)
    jac = fitter.full_state_jacobian(p).toarray()
    assert calls == np.repeat(np.arange(N_STATE), 2).tolist()
    m = len(fitter.residuals(p, data_only=True))
    gated = ~fitter.image_active.ravel()
    assert np.count_nonzero(jac[:m, gated]) == 0
    assert np.all(np.linalg.norm(jac[m:, gated], axis=0) > 0)
    assert np.linalg.norm(jac[:m, 10]) > 0
    for j in range(len(p)):
        delta = np.zeros_like(p)
        delta[j] = 1e-6
        expected = (fitter.residuals(p + delta) - fitter.residuals(p - delta)) / 2e-6
        np.testing.assert_allclose(jac[:, j], expected, atol=1e-8, rtol=1e-7)


def test_unknown_contours_and_nonuniform_time_priors_match_tracking():
    rotor, cams, obs, times, initial, _ = scene(np.array([0., .07, .2]), [230., 230., 230.])
    mask = obs[0][0].mask
    known = np.ones_like(mask, bool)
    known[:180] = False
    obs[0][0] = recon.Obs(np.where(known, mask, 0), known=known)
    initial[:, 10] = [.3, .2, .1]
    initial[:, 1] = [1., 2., 4.]
    initial[-1, 0] += .1
    fitter = WindowSurfaceFitter(rotor, cams, obs, times, initial, WindowFitConfig(full_state=True))
    data = fitter.residuals(fitter.x0, data_only=True)
    expected = []
    for state, cameras, observations in zip(initial, cams, obs):
        local = state.copy()
        local[0] -= 360.
        r = recon.Fitter(rotor, cameras).residuals(local, observations, local, .5)
        expected.extend(r[:-2*N_STATE])
    np.testing.assert_allclose(data, expected, atol=1e-9, rtol=0)
    dt = np.diff(times)
    acceleration = np.diff(np.diff(initial[:, 0]) / dt) / dt.mean()
    absolute = (initial[:, 1:] - recon.PRIOR_MU[1:]) / recon.PRIOR_SIG[1:]
    steps = np.diff(initial[:, 1:], axis=0) / recon.SIG_STEP[1:]
    prior = recon.EDGE_PX * np.r_[absolute.ravel(), .5 * steps.ravel(), .5 * acceleration / 300.]
    np.testing.assert_allclose(fitter.residuals(fitter.x0)[len(data):], prior, atol=1e-12)


@pytest.mark.parametrize('count', [1, 79, 80, 81, 120, 121, 601])
def test_windows_keep_each_frame_once(count):
    plan = list(windows(count))
    assert [i for _, _, lo, hi in plan for i in range(lo, hi)] == list(range(count))
    assert all(0 <= a <= lo < hi <= b <= count and b-a <= 80 for a, b, lo, hi in plan)
    for left, right in zip(plan, plan[1:]):
        assert left[1] - right[0] == 40
        assert left[3] == right[2] == right[0] + 20


def test_parallel_cli_keeps_nonconverged_windows(tmp_path):
    cfg = TurbineConfig(n_sections=8, n_ring=8).to_dict()
    root = tmp_path / 'input'
    root.mkdir()
    assert cv2.imwrite(str(root / 'rgb.png'), np.zeros((12, 16, 3), np.uint8))
    assert cv2.imwrite(str(root / 'mask.png'), np.zeros((12, 16), np.uint8))
    transform = np.eye(4)
    transform[2, 3] = 200.
    cam = dict(name='A', W=16, H=12, K=[[20, 0, 7.5], [0, 20, 5.5], [0, 0, 1]],
               T_cv_from_model=transform.tolist(), rgb='rgb.png', mask='mask.png')
    ids = range(99, 182)
    bundle = dict(schema='blade-surface-input.v1', extrinsic_from_frame='model',
                  pixel_coordinates='original_image_pixel_centers', color_order='RGB',
                  turbine=cfg, frames=[dict(frame=i, t=i / 10., cameras=[cam]) for i in ids])
    (root / 'input_bundle.json').write_text(json.dumps(bundle), encoding='utf-8')
    state = recon.PRIOR_MU.copy()
    state[4] += 1.
    source = dict(turbine=cfg, fps=10., state_names=STATE_NAMES,
                  bound_diagnostics=dict(total_frames=len(ids)),
                  frames=[dict(frame=i, t=i / 10., state=state.tolist(),
                               active_bounds=[dict(state='pitch1', side='lower')]) for i in ids])
    path = tmp_path / 'recon.json'
    path.write_text(json.dumps(source), encoding='utf-8')
    out = tmp_path / 'output'
    script = Path(__file__).resolve().parents[2] / 'scripts/reconstruction/refine_window.py'
    subprocess.run([sys.executable, str(script), '--recon', str(path), '--input', str(root),
                    '--output', str(out), '--frames', '100', '180', '--workers', '2',
                    '--max-nfev', '1'], check=True)
    result = json.loads((out / 'recon.json').read_text(encoding='utf-8'))
    manifest = json.loads((out / 'solver_manifest.json').read_text(encoding='utf-8'))
    assert [f['frame'] for f in result['frames']] == list(range(100, 181))
    assert 'bound_diagnostics' not in result
    assert all('active_bounds' not in f for f in result['frames'])
    assert all(not f['success'] and f['reconstruction_status'] == 'window_not_converged'
               for f in result['frames'])
    assert [(w['keep_first'], w['keep_last']) for w in manifest['windows']] == [(100, 159), (160, 180)]
    for w in manifest['windows']:
        assert not w['success'] and w['status'] == 0 and w['nfev'] == 1
        assert w['bound_hit_count'] == 0
