"""Smooth hidden blade states offline using only a completed recon.json.

    python scripts/reconstruction/smooth_hidden_states.py --recon run/recon.json --output smoothed/recon.json

For blade b (0..2), psi = state[0] + 120*b degrees. Fit a0 + ac*cos(psi)
+ as*sin(psi) + o_b with constant zero-sum offsets. Pitch omits ac and as.
Every channel uses the entire sequence, with Gaussian initial and offset
priors and independent coefficient increments of std walk * sqrt(dt in s).
Only image residuals receive Huber weights. Total tip flap uses both modes,
with std hypot(std1, std2) assuming zero covariance (none is exported).
The effective std is hypot(image std, model floor).

Measurements require a valid frame, >=15% observed sections among xi > 0.4,
finite image std and distance >0.001 from both bounds for each component.
Replace only missing channels, storing predicted flap as (total, 0). Original
image diagnostics remain attached to the input fit. Replaced posterior_std
entries are null. A channel with no measurements is left unchanged. A blade
never measured borrows the shared motion with its offset regularized toward
zero. One frame uses just the initial and offset priors with its measurements.
No contours, reference trajectories or accuracy scores are used.
"""

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from blade_recon.model import BladeTemplate, N_STATE, STATE_NAMES, TurbineConfig


# Mirror recon.LB/UB without importing the OpenCV reconstruction pipeline.
LB = np.array([-np.inf] + [-5.] * 3 + [-3.] * 3 + [-2.] * 3 + [-3.] * 3)
UB = np.array([np.inf] + [90.] * 3 + [12.] * 3 + [2.] * 3 + [3.] * 3)
OUTER_XI, MIN_FRACTION, BOUND_MARGIN = 0.4, 0.15, 0.001
HUBER_DELTA, MAX_SOLVES, WEIGHT_TOL = 1.5, 8, 1e-6
OFFSETS = np.array([[-1., -1.], [1., 0.], [0., 1.]])


@dataclass(frozen=True)
class Channel:
    starts: tuple
    unit: str
    floor: float
    walk_per_sqrt_s: tuple
    offset_std: float
    initial_mean: tuple
    initial_std: tuple


# Coefficient order: mean, cosine, sine. Floors follow PhysPrior's residual
# scales. Collective motion can drift faster than the once-per-turn amplitudes.
CHANNELS = {
    'pitch': Channel((1,), 'deg', .8, (.25,), .02, (0.,), (25.,)),
    'total_flap': Channel((4, 10), 'm', .4, (.08, .025, .025), .5,
                          (3., 0., 0.), (3., .5, .5)),
    'edge': Channel((7,), 'm', .12, (.025, .01, .01), .1,
                    (0., 0., 0.), (.5, .3, 1.)),
}


def _prior(dt, channel):
    """Sparse rows for the initial coefficients, random walk and all three offsets."""
    k = len(channel.initial_std)
    step_std = np.sqrt(dt[:, None]) * channel.walk_per_sqrt_s
    scale = 1. / np.r_[channel.initial_std, step_std.ravel()]
    walk = sparse.diags(scale)
    if len(dt):
        walk -= sparse.diags(scale[k:], -k, shape=walk.shape)
    prior = sparse.block_diag((walk, OFFSETS / channel.offset_std), format='csr')
    target = np.zeros(prior.shape[0])
    target[:k] = np.asarray(channel.initial_mean) / channel.initial_std
    return prior, target


def _fit(dt, basis, mask, values, sigma, channel):
    """Solve whole-sequence weighted least squares, reweighting only image rows."""
    n, _, k = basis.shape
    t, b = np.nonzero(mask)
    std = np.hypot(sigma[t, b], channel.floor)
    cols = np.column_stack((k * t[:, None] + np.arange(k),
                            np.broadcast_to(n * k + np.arange(2), (len(t), 2))))
    design = np.column_stack((basis[t, b], OFFSETS[b])) / std[:, None]
    row_ptr = np.arange(len(t) + 1) * (k + 2)
    image = sparse.csr_matrix((design.ravel(), cols.ravel(), row_ptr), shape=(len(t), n * k + 2))
    y = values[t, b] / std
    prior, target = _prior(dt, channel)
    precision, rhs = prior.T @ prior, prior.T @ target
    weights = np.ones(len(t))
    for _ in range(MAX_SOLVES):
        weighted_t = image.multiply(weights[:, None]).T
        # Eliminate time blocks first, leaving the two global offsets last.
        normal = (precision + weighted_t @ image).tocsc()
        x = spsolve(normal, rhs + weighted_t @ y, permc_spec='NATURAL')
        if not np.isfinite(x).all():
            raise ValueError('non-finite solution in hidden-state fit')
        residual = np.abs(image @ x - y)
        updated = HUBER_DELTA / np.maximum(HUBER_DELTA, residual)
        if np.max(np.abs(updated - weights)) < WEIGHT_TOL:
            break
        weights = updated
    return np.einsum('tbk,tk->tb', basis, x[:-2].reshape(n, k)) + OFFSETS @ x[-2:]


def _measurements(state, std, visible, channel):
    """Reject a total-flap sample once if either contributing mode hits a bound."""
    indices = np.asarray(channel.starts)[:, None] + np.arange(3)
    parts, errors = state[:, indices], std[:, indices]
    candidate = visible & np.all(np.isfinite(errors) & (errors >= 0), axis=1)
    near = np.any((parts <= LB[indices] + BOUND_MARGIN) |
                  (parts >= UB[indices] - BOUND_MARGIN), axis=1)
    return (candidate & ~near, int(np.count_nonzero(candidate & near)),
            parts.sum(axis=1), np.hypot.reduce(errors, axis=1))


def _inputs(rows, turbine):
    """Read the reconstruction layout and compute the shared outer-section gate."""
    if not rows:
        raise ValueError('expected at least one frame')
    times = np.array([r['t'] for r in rows], float)
    dt = np.diff(times)
    if not np.isfinite(times).all() or np.any(dt <= 0):
        raise ValueError('expected finite, strictly increasing timestamps')
    state = np.array([r['state'] for r in rows], float)
    std = np.array([r['observation_std'] for r in rows], float)
    shape = (len(rows), N_STATE)
    if state.shape != shape or std.shape != shape or any(len(r['posterior_std']) != N_STATE for r in rows):
        raise ValueError('expected 13 state and uncertainty entries per frame')
    if not np.isfinite(state).all():
        raise ValueError('expected finite input states')
    outer = BladeTemplate(TurbineConfig.from_dict(turbine)).xi > OUTER_XI
    seen = np.asarray([r['observed_sections'] for r in rows])
    if seen.shape != (len(rows), 3, len(outer)) or not outer.any() or not np.isin(seen, [0, 1]).all():
        raise ValueError('expected binary observed_sections matching the turbine sections')
    valid = np.array([r['reconstruction_valid'] is True for r in rows])
    visible = valid[:, None] & (seen[:, :, outer].mean(axis=2) >= MIN_FRACTION)
    return dt, state, std, visible


def smooth(data):
    """Return a new reconstruction, keeping valid observations and metadata intact."""
    if 'hidden_state_smoothing' in data:
        raise ValueError('expected an unsmoothed reconstruction')
    if data['state_names'] != STATE_NAMES:
        raise ValueError('unexpected reconstruction state layout')
    rows = data['frames']
    dt, state, std, visible = _inputs(rows, data['turbine'])
    psi = np.deg2rad(state[:, :1] + 120 * np.arange(3))
    basis = np.stack((np.ones_like(psi), np.cos(psi), np.sin(psi)), axis=2)
    output = [dict(r, state=r['state'].copy(), posterior_std=r['posterior_std'].copy()) for r in rows]
    stats, replaced = {}, {}
    for name, channel in CHANNELS.items():
        mask, excluded, values, sigma = _measurements(state, std, visible, channel)
        stats[name] = dict(measurements=int(mask.sum()), excluded_at_bounds=excluded,
                           measurements_by_blade=mask.sum(axis=0).tolist())
        if not mask.any() or mask.all():
            stats[name]['status'] = 'unchanged_all_observed' if mask.all() else 'unchanged_no_measurements'
            continue
        stats[name]['status'] = 'fit'
        prediction = _fit(dt, basis[:, :, :len(channel.initial_std)], mask, values, sigma, channel)
        first = channel.starts[0] + np.arange(3)
        prediction = np.clip(prediction, LB[first], UB[first])
        for t, b in zip(*np.nonzero(~mask)):
            row = output[t]
            for start in channel.starts:
                row['state'][start + b] = float(prediction[t, b]) if start == channel.starts[0] else 0.
                row['posterior_std'][start + b] = None
            replaced.setdefault((t, b), []).append(name)
    result = np.array([r['state'] for r in output])
    if not np.all((result >= LB) & (result <= UB)):
        raise ValueError('cannot preserve unmeasured channel outside reconstruction bounds')
    audit = dict(
        parameters=dict(outer_xi_gt=OUTER_XI, min_fraction=MIN_FRACTION, bound_margin=BOUND_MARGIN,
                        huber_delta=HUBER_DELTA, max_solves=MAX_SOLVES, weight_tolerance=WEIGHT_TOL,
                        coefficient_order=['mean', 'cos', 'sin'], flap_std='hypot(std1, std2)',
                        channels={name: asdict(c) for name, c in CHANNELS.items()}),
        channels=stats,
        replacements=[dict(frame=rows[t]['frame'], blade=int(b), channels=names)
                      for (t, b), names in sorted(replaced.items())])
    return dict(data, frames=output, hidden_state_smoothing=audit)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--recon', required=True, type=Path, help='input recon.json')
    parser.add_argument('--output', required=True, type=Path, help='new JSON file, never overwritten')
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error(f'output already exists: {args.output}')
    try:
        data = json.loads(args.recon.read_text(encoding='utf-8'))
        payload = json.dumps(smooth(data), ensure_ascii=False, allow_nan=False)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(payload + '\n')
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
