"""Refine a completed reconstruction using overlapping contour-only windows."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
from statistics import median
import sys
import time

# Spawned workers inherit these limits before importing any numerical libraries.
if __name__ in ('__main__', '__mp_main__'):
    for key in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
                'VECLIB_MAXIMUM_THREADS', 'BLIS_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        os.environ[key] = '1'

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'blade_recon'))
import cv2

import recon
from camera import Camera
from input_adapter import InputSequence
from texture import validate_saved_cameras
from model import N_STATE, STATE_NAMES, Rotor, TurbineConfig
from window_surface_fit import WindowFitConfig, WindowSurfaceFitter


WINDOW, OVERLAP = 80, 40


def windows(count):
    """Half-open solve and keep intervals. Split each overlap at its midpoint."""
    start = 0
    while start < count:
        stop = min(start + WINDOW, count)
        first = start + OVERLAP // 2 if start else 0
        last = stop - OVERLAP // 2 if stop < count else count
        yield start, stop, first, last
        if stop == count:
            break
        start = stop - OVERLAP


def check_calibrations(root, rows):
    """Check every requested calibration before dispatch, without loading the full RGB sequence."""
    path = root / 'input_bundle.json'
    if path.is_file():
        bundle = json.loads(path.read_text(encoding='utf-8'))
        by_frame = {f['frame']: f['cameras'] for f in bundle['frames']}
        for row in rows:
            if row['frame'] not in by_frame:
                raise ValueError(f"Missing input frame {row['frame']}")
            cameras = [Camera(c['name'], c['W'], c['H'], c['K'], c['T_cv_from_model'])
                       for c in by_frame[row['frame']]]
            validate_saved_cameras(row, cameras)
    else:
        meta = json.loads((root / 'cameras.json').read_text(encoding='utf-8'))
        cameras = [Camera.from_dict(c) for c in meta['cameras']]
        for row in rows:
            validate_saved_cameras(row, cameras)


def solve_window(job):
    root, turbine, rows, first, stop, max_nfev = job
    started = time.perf_counter()
    cv2.setNumThreads(1)
    inputs = InputSequence(root, segmenter=recon.segment, selected_frames=[r['frame'] for r in rows])
    cameras, observations = [], []
    try:
        if inputs.cfg.to_dict() != TurbineConfig.from_dict(turbine).to_dict():
            raise ValueError('input and reconstruction turbine configurations differ')
        rotor = Rotor(inputs.cfg)
        for row in rows:
            record = inputs.read_frame(row['frame'], row['t'])
            validate_saved_cameras(row, record.cameras)
            cameras.append(record.cameras)
            known = record.known_contours
            observations.append([recon.Obs(mask, known=None if known is None else known[i])
                                 for i, mask in enumerate(record.masks)])
    finally:
        inputs.close()
    retained_ids = {r['frame'] for r in rows[first:stop]}
    accesses = [a for a in inputs.access_log if
                (a['frame'] in retained_ids if 'frame' in a else first == 0)]
    del inputs
    fitter = WindowSurfaceFitter(rotor, cameras, observations, [r['t'] for r in rows],
                                 [r['state'] for r in rows],
                                 WindowFitConfig(full_state=True, max_nfev=max_nfev))
    result = fitter.solve()
    solver = result.solver
    kept = []
    for f in range(first, stop):
        row = rows[f].copy()
        state = result.states[f]
        obs = observations[f]
        camera_count = sum(bool(o.has) for o in obs)
        rank = result.diagnostics['observation_rank'][f]
        valid = solver['success'] and rank > 0
        seen = fitter.frame_fitters[f].observed_sections(state, obs)
        if not valid:
            seen.fill(False)
        support = [dict(camera=c.name, unknown_pixel_fraction=float(1. - o.known.mean()))
                   for c, o in zip(cameras[f], obs)]
        for key in ('std', 'initialization_search', 'texture_geometry', 'edge_refinement', 'active_bounds'):
            row.pop(key, None)
        row.update(state=state.tolist(), observed_sections=seen.astype(int).tolist(),
                   solver=solver, success=solver['success'], nfev=solver['nfev'],
                   cost=solver['cost'], cost_scope='window', geometry_acceptance='NOT_EVALUATED',
                   reconstruction_valid=valid,
                   reconstruction_status=('window_not_converged' if not solver['success'] else
                                          'prior_prediction' if not camera_count else
                                          'unidentifiable' if not rank else
                                          'image_constrained' if rank == N_STATE else 'prior_assisted'),
                   observation_camera_count=camera_count, observation_rank=rank, contour_support=support,
                   observation_std=[None] * N_STATE, posterior_std=[None] * N_STATE,
                   uncertainty_status=['not_computed'] * N_STATE,
                   image_active=result.diagnostics['image_active'][f])
        kept.append(row)
    summary = dict(first_frame=rows[0]['frame'], last_frame=rows[-1]['frame'],
                   keep_first=kept[0]['frame'], keep_last=kept[-1]['frame'],
                   elapsed_s=time.perf_counter() - started, **solver)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    azimuths = {row['frame']: float(state[0]) for row, state in zip(rows, result.states, strict=True)}
    return kept, summary, accesses, azimuths


def aligned_frames(results):
    """Align local unwrapped phases by the median difference on shared source frames."""
    frames = []
    previous = None
    for kept, _, _, angles in results:
        offset = 0
        if previous is not None:
            overlap = previous.keys() & angles.keys()
            if not overlap:
                raise RuntimeError('adjacent windows have no shared frames')
            offset = 360 * round(median(previous[k] - angles[k] for k in overlap) / 360)
        if offset:
            for row in kept:
                row['state'][0] += offset
        previous = {k: angle + offset for k, angle in angles.items()}
        frames.extend(kept)
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recon', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path, help='new directory for recon.json')
    parser.add_argument('--frames', nargs=2, type=int, metavar=('FIRST', 'LAST'),
                        help='inclusive source frame IDs')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--max-nfev', type=int, default=60)
    args = parser.parse_args()
    if min(args.workers, args.max_nfev) < 1:
        parser.error('workers and max-nfev must be positive')
    started = time.perf_counter()
    root = args.input.resolve()
    data = json.loads(args.recon.read_text(encoding='utf-8'))
    if data['state_names'] != STATE_NAMES:
        parser.error('reconstruction state layout does not match the rotor')
    rows = data['frames']
    if args.frames:
        first, last = args.frames
        rows = [r for r in rows if first <= r['frame'] <= last]
        if not rows or rows[0]['frame'] != first or rows[-1]['frame'] != last:
            parser.error('both inclusive frame endpoints must exist in the reconstruction')
    if not rows or any(a['frame'] >= b['frame'] or a['t'] >= b['t'] for a, b in zip(rows, rows[1:])):
        parser.error('expected nonempty, strictly increasing frame IDs and timestamps')
    if os.path.lexists(args.output):
        raise FileExistsError(args.output)
    check_calibrations(root, rows)
    jobs = [(root, data['turbine'], rows[a:b], lo-a, hi-a, args.max_nfev)
            for a, b, lo, hi in windows(len(rows))]
    if len(jobs) == 1 or args.workers == 1:
        results = list(map(solve_window, jobs))
    else:
        with ProcessPoolExecutor(max_workers=min(args.workers, len(jobs))) as pool:
            results = list(pool.map(solve_window, jobs))
    frames = aligned_frames(results)
    if [r['frame'] for r in frames] != [r['frame'] for r in rows]:
        raise RuntimeError('window assembly lost or duplicated source frames')
    for i, row in enumerate(frames):
        dt = row['t'] - frames[i-1]['t'] if i else None
        row.update(rpm=abs(row['state'][0] - frames[i-1]['state'][0]) / (6 * dt) if i else 0.,
                   rpm_status='window_difference' if i else 'not_initialized', rpm_observation_dt=dt)
    params = dict(window_size=WINDOW, overlap=OVERLAP, workers=args.workers,
                  max_nfev=args.max_nfev, full_state=True, temporal_weight=0.5)
    manifest = dict(input=str(root), initial_recon=str(args.recon.resolve()), fit_scale=1.0,
                    options=params, windows=[summary for _, summary, _, _ in results],
                    elapsed_s=time.perf_counter() - started)
    data.update(frames=frames, run_status='COMPLETED', params=params,
                source=dict(data.get('source', {}), input=str(root), fit_scale=1.0),
                uncertainty_contract='Window uncertainties are not computed. Observation rank uses only gated image rows.',
                window_refinement=manifest)
    data.pop('texture_geometry', None)
    data.pop('bound_diagnostics', None)
    data['input_access_log'] = [entry for _, _, accesses, _ in results for entry in accesses]
    args.output.mkdir(parents=True, exist_ok=False)
    for name, payload in [('solver_manifest.json', manifest), ('recon.json', data)]:
        (args.output / name).write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=1),
                                        encoding='utf-8')
    print(f"{len(frames)} frames, {len(jobs)} windows, {time.perf_counter()-started:.3f} s", flush=True)


if __name__ == '__main__':
    main()
