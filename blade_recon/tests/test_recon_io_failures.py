"""Input preservation and error handling for reconstruction media."""
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import cv2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preview
import recon
import synth
from input_adapter import InputSequence
from test_input_recon import bundle, legacy


def test_selected_image_cannot_overwrite_source_manifest(tmp_path):
    meta = bundle(tmp_path)
    manifest = tmp_path / 'input_bundle.json'
    meta['frames'][0]['cameras'][0]['rgb'] = manifest.name
    manifest.write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        InputSequence(tmp_path, max_frames=1)
    assert [f['frame'] for f in json.loads(manifest.read_text())['frames']] == [42, 44]


@pytest.mark.parametrize('role', ['rgb', 'mask'])
def test_empty_bundle_image_reports_unreadable_input(tmp_path, role):
    meta = bundle(tmp_path)
    (tmp_path / meta['frames'][0]['cameras'][0][role]).write_bytes(b'')
    with pytest.raises(ValueError, match='unreadable image/mask'):
        InputSequence(tmp_path)


def test_video_setup_failure_releases_all_cameras(tmp_path, monkeypatch):
    legacy(tmp_path, {'A': [0], 'B': [0]})
    captures = []
    for name, fps in [('A', 10), ('B', 0)]:
        (tmp_path / (name + '.mp4')).touch()
        capture = Mock()
        capture.get.side_effect = {cv2.CAP_PROP_FPS: fps, cv2.CAP_PROP_FRAME_COUNT: 1,
                                   cv2.CAP_PROP_FRAME_WIDTH: 16, cv2.CAP_PROP_FRAME_HEIGHT: 12}.__getitem__
        captures.append(capture)
    monkeypatch.setattr(cv2, 'VideoCapture', Mock(side_effect=captures))
    with pytest.raises(ValueError, match='invalid video'):
        InputSequence(tmp_path)
    for capture in captures:
        capture.release.assert_called_once()


def test_overlay_open_failure_closes_inputs_and_writer(tmp_path, monkeypatch):
    bundle(tmp_path, (42,))
    inputs = InputSequence(tmp_path)
    monkeypatch.setattr(inputs, 'close', Mock(wraps=inputs.close))
    monkeypatch.setattr(recon, 'InputSequence', lambda *a, **kw: inputs)
    writer = Mock()
    writer.isOpened.return_value = False
    monkeypatch.setattr(cv2, 'VideoWriter', lambda *a: writer)
    monkeypatch.setattr(sys, 'argv', ['recon', '--data', str(tmp_path), '--out', str(tmp_path), '--overlay'])
    with pytest.raises(OSError, match='overlay_A.mp4'):
        recon.main()
    inputs.close.assert_called_once()
    writer.release.assert_called_once()
    assert not (tmp_path / 'recon.json').exists()


def test_preview_rejects_unopened_writer(tmp_path, monkeypatch):
    source = tmp_path / 'recon.json'
    source.write_text(json.dumps(dict(turbine={}, frames=[dict(
        frame=0, t=0., state=[0.] * 13, observed_sections=[[0] * 40] * 3)])))
    out = tmp_path / 'missing' / 'preview.mp4'
    monkeypatch.setattr(sys, 'argv', ['preview', '--recon', str(source), '--out', str(out)])
    with pytest.raises(OSError, match='preview.mp4'):
        preview.main()


@pytest.mark.parametrize('frames', [['4', '7'], []])
def test_synth_frames_require_png_before_output(tmp_path, monkeypatch, capsys, frames):
    out = tmp_path / 'synth'
    monkeypatch.setattr(sys, 'argv', ['synth', '--out', str(out), '--frames', *frames])
    with pytest.raises(SystemExit) as error:
        synth.main()
    assert error.value.code == 2
    assert '--frames requires --png' in capsys.readouterr().err
    assert not out.exists()


def test_synth_open_failure_closes_other_writers(tmp_path, monkeypatch):
    writers = [Mock(), Mock(), Mock()]
    writers[1].isOpened.return_value = False
    monkeypatch.setattr(cv2, 'VideoWriter', Mock(side_effect=writers))
    monkeypatch.setattr(sys, 'argv', ['synth', '--out', str(tmp_path), '--seconds', '0'])
    with pytest.raises(OSError, match='C2.mp4'):
        synth.main()
    for writer in writers[:2]:
        writer.release.assert_called_once()
    assert not (tmp_path / 'truth.json').exists()


def test_synth_reports_ffmpeg_failure(monkeypatch):
    process = Mock()
    process.wait.return_value = 1
    monkeypatch.setattr(synth.shutil, 'which', lambda name: name)
    monkeypatch.setattr(synth.subprocess, 'Popen', lambda *a, **kw: process)
    video = synth.VideoOut('C1.mp4', 16, 12, 10, True)
    with pytest.raises(OSError, match='ffmpeg.*C1.mp4'):
        video.release()
    process.stdin.close.assert_called_once()
    process.wait.assert_called_once()


@pytest.mark.parametrize('failed', ['C1', 'truth_mask_C1'])
def test_synth_rejects_failed_png_write(tmp_path, monkeypatch, failed):
    monkeypatch.setattr(cv2, 'imwrite', lambda path, image: Path(path).parent.name != failed)
    monkeypatch.setattr(sys, 'argv', ['synth', '--out', str(tmp_path), '--png', '--write-masks',
                                     '--frames', '4', '--scale', '0.02'])
    with pytest.raises(OSError, match=failed + '/000004.png'):
        synth.main()
    assert not (tmp_path / 'truth.json').exists()
