"""Offscreen Down encoder color conversion, process ownership and failure reporting."""
import json
import shutil
import subprocess
import sys
import threading
import time

import numpy as np
import pytest


@pytest.fixture
def manual_down(frontend_module, stub_module):
    stub_module('bpy_extras.io_utils', ExportHelper=type('ExportHelper', (), {}),
                ImportHelper=type('ImportHelper', (), {}))
    return frontend_module('wfrl_blender.manual_down_render')


def _encoder(script):
    return [sys.executable, '-c', script]


def _no_encoder_threads():
    return not any(thread.name == 'wfrl-down-encoder' for thread in threading.enumerate())


def test_offscreen_command_sets_bt709_matrix_range_and_transfer(manual_down):
    command = manual_down._offscreen_command('ffmpeg', 1920, 1080, 25, 'down.mp4')
    output = command[command.index('-i') + 2:]
    expected = {
        '-vf': 'vflip,scale=in_range=full:out_range=tv:out_color_matrix=bt709,'
               'setparams=range=limited:color_primaries=bt709:color_trc=iec61966-2-1:colorspace=bt709',
        '-pix_fmt': 'yuv420p', '-color_range': 'tv', '-colorspace': 'bt709',
        '-color_primaries': 'bt709', '-color_trc': 'iec61966-2-1',
    }
    for option, value in expected.items():
        assert output[output.index(option) + 1] == value


def test_offscreen_bt709_round_trip(manual_down, tmp_path):
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        pytest.skip('ffmpeg is unavailable')
    ffprobe = shutil.which('ffprobe')
    assert ffprobe is not None, 'ffprobe is required to check the encoded color tags'

    width, height, frames = 1920, 1080, 3
    rgb = (200, 40, 40)
    rgba = bytes((*rgb, 255)) * (width * height)
    output = tmp_path / 'down.mp4'
    command = manual_down._offscreen_command(ffmpeg, width, height, 25, output)
    with manual_down._offscreen_encoder(command, job={}) as send:
        for _ in range(frames):
            send(rgba)

    probe = subprocess.run(
        [ffprobe, '-v', 'error', '-select_streams', 'v:0', '-show_entries',
         'stream=color_space,color_primaries,color_range,color_transfer', '-of', 'json', str(output)],
        capture_output=True, check=True, encoding='utf-8', timeout=30)
    assert json.loads(probe.stdout)['streams'][0] == {
        'color_space': 'bt709', 'color_primaries': 'bt709', 'color_range': 'tv', 'color_transfer': 'iec61966-2-1'}

    decoded = subprocess.run(
        [ffmpeg, '-v', 'error', '-nostdin', '-i', str(output), '-vf',
         'scale=in_color_matrix=bt709:in_range=tv:out_range=full', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'],
        capture_output=True, check=True, timeout=30)
    pixels = np.frombuffer(decoded.stdout, dtype=np.uint8).reshape(frames, height, width, 3)
    for channel, expected in enumerate(rgb):
        values = pixels[..., channel]
        assert expected - 2 <= values.min() <= values.max() <= expected + 2


def test_encoder_reports_ffmpeg_reason_when_it_exits_mid_stream(manual_down):
    script = "import sys; sys.stderr.write('Unknown encoder libx264\\n'); sys.exit(1)"
    chunk = b'\0' * (1 << 20)
    started = time.monotonic()
    with pytest.raises(RuntimeError) as failure:
        with manual_down._offscreen_encoder(_encoder(script), job={}) as send:
            for _ in range(10_000):
                send(chunk)
    message = str(failure.value)
    assert 'Unknown encoder libx264' in message and '（1）' in message
    assert isinstance(failure.value.__cause__, OSError)
    assert time.monotonic() - started < 10
    assert _no_encoder_threads()


def test_encoder_reports_ffmpeg_reason_after_reading_all_input(manual_down):
    script = ("import sys; sys.stdin.buffer.read(); "
              "sys.stderr.write('No space left on device\\n'); sys.exit(1)")
    with pytest.raises(RuntimeError) as failure:
        with manual_down._offscreen_encoder(_encoder(script), job={}) as send:
            send(b'frame' * 1000)
    message = str(failure.value)
    assert 'No space left on device' in message and '（1）' in message
    assert _no_encoder_threads()


def test_encoder_finishes_after_ffmpeg_consumes_every_frame(manual_down, tmp_path):
    output = tmp_path / 'frames.bin'
    script = ("import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())")
    frames = [bytes([index]) * 4096 for index in range(8)]
    with manual_down._offscreen_encoder([*_encoder(script), str(output)], job={}) as send:
        for frame in frames:
            send(frame)
    assert output.read_bytes() == b''.join(frames)
    assert _no_encoder_threads()
