"""Results whose rotor speed is null, absent or not yet estimated stay readable."""
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preview
import texture
from model import Rotor, TurbineConfig
from test_texture_fusion_gc import fusion_args, legacy, reconstruction

UNKNOWN = [{'rpm': None}, {}, {'rpm': 0.0, 'rpm_status': 'not_initialized'}]


def observed(result, config, speeds):
    for frame, speed in zip(result['frames'], speeds, strict=True):
        frame.update(speed, observed_sections=np.ones((3, config.n_sections), int).tolist())
    return result


def test_preview_labels_unknown_speed_and_keeps_known_values(tmp_path, monkeypatch):
    config = TurbineConfig(n_sections=8, n_ring=8)
    speeds = [*UNKNOWN, {'rpm': 12.1, 'rpm_status': 'image_estimated'}, {'rpm': 0.0, 'rpm_status': 'image_estimated'}]
    recon = tmp_path / 'recon.json'
    recon.write_text(json.dumps(observed({'fps': 10., 'turbine': config.to_dict(), 'frames': [
        {'frame': i, 't': i / 10, 'state': [0.] * 13} for i in range(len(speeds))]}, config, speeds)))
    labels, put_text = [], preview.cv2.putText
    monkeypatch.setattr(preview.cv2, 'putText', lambda img, text, *a: (labels.append(text), put_text(img, text, *a))[1])
    monkeypatch.setattr(sys, 'argv', ['preview.py', '--recon', str(recon), '--out', str(tmp_path / 'p.mp4')])
    preview.main()
    shown = [text.split('rpm=')[1].split()[0] for text in labels if 'rpm=' in text]
    assert shown == ['--', '--', '--', '12.1', '0.0']


@pytest.mark.parametrize('speed', UNKNOWN)
def test_fusion_applies_no_motion_blur_weight_without_a_speed(tmp_path, monkeypatch, speed):
    legacy(tmp_path, {'A': [0, 1]})
    args = fusion_args(tmp_path)
    args.exposure_ms = 1.
    source = texture.InputSequence(tmp_path, segmenter=texture.RC.segment)
    result = observed(reconstruction(source), source.cfg, [speed, {'rpm': 12.}])
    used = []
    monkeypatch.setattr(texture, 'frame_views', lambda rotor, atlas, cams, imgs, masks, state, seen, omega, exposure, faces:
                        used.append((omega, exposure)) or [])
    rotor = Rotor(source.cfg)
    texture.run_pass(args, rotor, texture.Atlas(rotor.tpl, 1., 8), result)
    assert used == [(0., .001), (72., .001)]


@pytest.mark.parametrize('exposure, skip, notice', [('1', '0', 3), ('1', '1', 2), ('1', '3', None), ('0', '0', None)])
def test_notice_counts_only_fused_frames_without_a_speed(tmp_path, monkeypatch, capsys, exposure, skip, notice):
    legacy(tmp_path, {'A': [0, 1, 2, 3]})
    source = texture.InputSequence(tmp_path, segmenter=texture.RC.segment)
    recon = tmp_path / 'recon.json'
    recon.write_text(json.dumps(observed(reconstruction(source), source.cfg, [*UNKNOWN, {'rpm': 12.}])))
    monkeypatch.setattr(sys, 'argv', ['texture.py', '--data', str(tmp_path), '--recon', str(recon), '--exposure-ms',
                                      exposure, '--skip', skip, '--atlas-dr', '1', '--atlas-cols', '8'])
    monkeypatch.setattr(texture, 'frame_views', lambda *a: [('A', 0, slice(0, 1), *[np.ones((1, 8))] * 4)])
    texture.main()
    out = capsys.readouterr().out
    assert ('没有转速估计' in out) is (notice is not None)
    assert notice is None or '有 %d 帧没有转速估计' % notice in out
