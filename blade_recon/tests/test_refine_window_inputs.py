"""Window boundaries and camera checks with synthetic fitted states."""
import json
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from scripts.reconstruction import refine_window as window


def setup_run(tmp_path, monkeypatch, ids, *, mismatch=False):
    root = tmp_path / 'input'
    root.mkdir()
    camera = dict(name='T1Down', W=8, H=4, K=np.eye(3).tolist(),
                  T_cv_from_model=np.eye(4).tolist(), rgb='rgb.png', mask='mask.png')
    assert cv2.imwrite(str(root / 'rgb.png'), np.zeros((4, 8, 3), np.uint8))
    assert cv2.imwrite(str(root / 'mask.png'), np.zeros((4, 8), np.uint8))
    frames = [dict(frame=i, t=i / 10, cameras=[camera]) for i in ids]
    bundle = dict(schema='blade-surface-input.v1', extrinsic_from_frame='model',
                  pixel_coordinates='original_image_pixel_centers', color_order='RGB',
                  turbine={}, frames=frames)
    (root / 'input_bundle.json').write_text(json.dumps(bundle), encoding='utf-8')
    rows = [dict(f, state=[6. * f['frame']] + [0.] * 12) for f in frames]
    if mismatch:
        transform = np.eye(4)
        transform[0, 3] = 2.
        rows[-1]['cameras'] = [dict(camera, T_cv_from_model=transform.tolist())]
    path, output = tmp_path / 'recon.json', tmp_path / 'result'
    path.write_text(json.dumps(dict(state_names=window.STATE_NAMES, turbine={}, frames=rows)),
                    encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['refine', '--recon', str(path), '--input', str(root),
                                     '--output', str(output), '--workers', '1'])
    return output


def test_late_camera_mismatch_stops_before_any_fit_or_output(tmp_path, monkeypatch):
    output = setup_run(tmp_path, monkeypatch, range(81), mismatch=True)
    monkeypatch.setattr(window, 'solve_window', lambda job: pytest.fail('started a fit'))
    with pytest.raises(ValueError, match='calibration mismatch at frame 80'):
        window.main()
    assert not output.exists()


@pytest.mark.parametrize('gap', [0, 60, 120])
def test_overlap_turns_are_aligned_before_rpm(tmp_path, monkeypatch, gap):
    ids = [i + gap * (i // 35) for i in range(121)]
    output = setup_run(tmp_path, monkeypatch, ids)

    class SyntheticFit:
        def __init__(self, rotor, cameras, observations, times, initial, config):
            self.states = np.array(initial)
            # Each window starts on its own turn and advances six degrees per sample.
            self.states[:, 0] = self.states[0, 0] + 6. * np.arange(len(initial))
            self.frame_fitters = [self] * len(initial)

        def observed_sections(self, state, observations):
            return np.zeros((3, 4), bool)

        def solve(self):
            return SimpleNamespace(states=self.states, solver=dict(success=True, cost=0., nfev=1),
                                   diagnostics=dict(observation_rank=[0] * len(ids),
                                                    image_active=[False] * len(ids)))

    monkeypatch.setattr(window, 'WindowSurfaceFitter', SyntheticFit)
    monkeypatch.setattr(window.recon, 'Obs', lambda mask, known: SimpleNamespace(has=False, known=known))
    window.main()
    frames = json.loads((output / 'recon.json').read_text(encoding='utf-8'))['frames']
    assert [r['frame'] for r in frames] == ids
    assert [r['state'][0] for r in frames] == [6. * i for i in range(len(ids))]
    assert frames[0]['rpm'] == 0.
    for left, right in zip(frames, frames[1:]):
        assert right['rpm'] == 6. / (6 * (right['t'] - left['t']))
