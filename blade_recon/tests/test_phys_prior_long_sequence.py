"""Periodic physical prior stays accurate and bounded over long sequences."""
import math
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recon import RLS, PhysPrior


def simulate(frames, seed=0):
    rng = np.random.default_rng(seed)
    prior, xi, seen = PhysPrior(), np.linspace(0, 1, 40), np.ones((3, 40), bool)
    offsets, psi, errors = np.array([.6, -.3, -.3]), 0.0, []
    for _ in range(frames):
        psi += 7.26                                   # 12.1 rpm at 10 fps
        state = np.zeros(13); state[0] = psi
        for b in range(3):
            phase = math.radians(psi + 120 * b)
            state[1 + b] = 2.0 + rng.normal(0, .05)
            state[4 + b] = 3.5 + .35 * math.cos(phase) + offsets[b] + rng.normal(0, .05)
            state[7 + b] = .3 * math.sin(phase) + rng.normal(0, .02)
        prior.update(state, seen, xi)
        ahead = psi + 7.26
        for b in range(3):
            mean, _ = prior.flap.predict(PhysPrior._h(ahead + 120 * b, b)[0])
            truth = 3.5 + .35 * math.cos(math.radians(ahead + 120 * b)) + offsets[b]
            errors.append(abs(mean - truth))
    return prior, np.asarray(errors)


class PhysPriorLongSequenceTests(unittest.TestCase):
    def test_prediction_stays_accurate_after_thousands_of_frames(self):
        prior, errors = simulate(4000)
        self.assertLess(errors[-3000:].mean(), .02)
        for rls in (prior.flap, prior.edge, prior.pitch):
            self.assertTrue(np.isfinite(rls.P).all())
            self.assertLess(np.abs(rls.P).max(), 1.0)
            np.testing.assert_array_equal(rls.P, rls.P.T)

    def test_blade_offsets_are_recovered_and_sum_to_zero(self):
        prior, _ = simulate(1500)
        basis = np.asarray(PhysPrior.OFFSET_BASIS)
        flap_offsets = basis @ prior.flap.th[2:]
        np.testing.assert_allclose(flap_offsets, [.6, -.3, -.3], atol=.02)
        self.assertAlmostEqual(float((basis @ prior.pitch.th[1:]).sum()), 0.0, places=12)

    def test_covariance_update_is_symmetric(self):
        rls = RLS(3)
        for k in range(50):
            rls.update([1.0, math.sin(k), math.cos(k)], 0.0)
        np.testing.assert_array_equal(rls.P, rls.P.T)


if __name__ == '__main__':
    unittest.main()
