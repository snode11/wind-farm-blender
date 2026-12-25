"""The figure scripts draw from the inputs they are given and write only where told."""
import json
from pathlib import Path
import sys

import numpy as np
import pytest

pytest.importorskip('matplotlib')
FOLDER = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(FOLDER), str(FOLDER / 'docs')]
import make_figures
import make_texture_figures
from synth import true_state

DATA = FOLDER / 'data/synth20'


def test_every_figure_is_drawn_from_a_result_without_standard_deviations(tmp_path, capsys):
    truth = json.loads((DATA / 'truth.json').read_text(encoding='utf-8'))
    turbine = json.loads((DATA / 'cameras.json').read_text(encoding='utf-8'))['turbine']
    seen = np.zeros((3, turbine['n_sections']), int)
    seen[:, 5:] = np.arange(turbine['n_sections'] - 5) % 2
    recon = tmp_path / 'recon.json'
    recon.write_text(json.dumps({'turbine': turbine, 'frames': [
        dict(frame, observed_sections=seen.tolist()) for frame in truth['frames']]}))
    documented = {path: path.stat().st_mtime_ns for path in (FOLDER / 'docs/fig').iterdir()}
    make_figures.main(['--data', str(DATA), '--recon', str(recon), '--out', str(tmp_path / 'fig')])
    drawn = {path.name.split('_')[0] for path in (tmp_path / 'fig').iterdir() if path.stat().st_size}
    assert drawn == {f'fig{i}' for i in range(1, 10)}
    assert '跳过 fig11' in capsys.readouterr().out                # no preview.mp4 beside this result
    assert documented == {path: path.stat().st_mtime_ns for path in (FOLDER / 'docs/fig').iterdir()}


@pytest.mark.parametrize('fps, spin', [(5, 1), (10, 1), (10, -1), (20, 1)])
def test_first_turn_follows_the_azimuth(fps, spin):
    truth = {'frames': [{'frame': k, 'state': true_state(k / fps, spin=spin).tolist()} for k in range(6 * fps)]}
    assert make_figures.first_turn(truth, truth) == 5 * fps           # 12.1 rpm takes 4.96 s a turn
    with pytest.raises(ValueError, match='不足一圈'):
        make_figures.first_turn({'frames': truth['frames'][:4 * fps]}, truth)


@pytest.mark.parametrize('script, name', [(make_figures, 'C1.mp4'), (make_texture_figures, 'C1')])
def test_missing_video_is_named(tmp_path, monkeypatch, script, name):
    monkeypatch.setattr(script, 'DATA', str(tmp_path))
    path = str(tmp_path / name) if script is make_figures else name
    with pytest.raises(FileNotFoundError, match=r'C1\.mp4'):
        script.read_frame(path, 0)
