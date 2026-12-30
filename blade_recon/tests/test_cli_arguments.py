"""synth.py and coverage.py refuse unusable arguments before writing anything."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from blade_recon import coverage, synth

SYNTH_FLOATS = ('--seconds', '--fps', '--scale', '--back', '--down', '--pitch-down', '--rpm', '--psi0',
                '--flap-mean', '--flap-1p', '--pitch-flap-gain', '--noise', '--exposure-ms')


@pytest.mark.parametrize('arguments, message', [
    *(([option, value], option + ' must be finite') for option in SYNTH_FLOATS for value in ('nan', 'inf')),
    (['--pitch', '2', 'nan', '2'], '--pitch must be finite'),
    (['--imb', '0', '0', 'inf'], '--imb must be finite'),
    (['--fps', '0'], '--fps must be positive'),
    (['--fps', '-10'], '--fps must be positive'),
    (['--scale', '0'], '--scale must be positive'),
    (['--scale', '-1'], '--scale must be positive'),
    (['--scale', '0.0001'], '--scale leaves an image without pixels'),
    (['--seconds', '-1'], '--seconds must not be negative'),
    (['--seconds', '0.01'], '--seconds is shorter than one frame'),
    (['--rpm', '-1'], '--rpm must not be negative'),
    (['--noise', '-1'], '--noise must not be negative'),
    (['--exposure-ms', '-5'], '--exposure-ms must not be negative'),
    (['--seed', '-1'], '--seed must not be negative'),
    (['--png', '--frames', '4', '-1'], '--frames must not be negative'),
])
def test_synth_refuses_the_argument_and_creates_nothing(tmp_path, monkeypatch, capsys, arguments, message):
    out = tmp_path / 'synth'
    monkeypatch.setattr(sys, 'argv', ['synth', '--out', str(out), *arguments])
    with pytest.raises(SystemExit) as error:
        synth.main()
    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize('arguments, frames', [
    (['--seconds', '0'], []),
    (['--seconds', '0.2'], [0, 1]),
    (['--frames', '75', '--seconds', '0', '--rpm', '0', '--noise', '0'], [75]),
])
def test_synth_keeps_accepting_usable_arguments(tmp_path, monkeypatch, arguments, frames):
    monkeypatch.setattr(sys, 'argv', ['synth', '--out', str(tmp_path), '--png', '--scale', '0.05', *arguments])
    synth.main()
    truth = json.loads((tmp_path / 'truth.json').read_text(encoding='utf-8'))
    assert [frame['frame'] for frame in truth['frames']] == frames
    assert len(list((tmp_path / 'C1').iterdir())) == len(frames)


@pytest.mark.parametrize('option', ['--back', '--down', '--pitch-down', '--yaw-step'])
@pytest.mark.parametrize('value', ['nan', 'inf'])
def test_coverage_refuses_values_that_are_not_finite(monkeypatch, capsys, option, value):
    monkeypatch.setattr(sys, 'argv', ['coverage', option, value])
    with pytest.raises(SystemExit) as error:
        coverage.main()
    printed = capsys.readouterr()
    assert error.value.code == 2
    assert option + ' must be finite' in printed.err
    assert not printed.out
