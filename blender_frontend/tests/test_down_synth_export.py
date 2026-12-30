"""Down synth media and annotation publication on a real temporary filesystem."""
import json
import os
from pathlib import Path
import tracemalloc
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest


@pytest.fixture
def export(frontend_module, monkeypatch):
    module = frontend_module('wfrl_blender.down_synth.export')
    monkeypatch.setattr(module.bpy.path, 'abspath', os.fspath)
    return module


def staged_job(export, tmp_path, fmt):
    render = tmp_path / 'render'
    destination = tmp_path / 'results'
    render.mkdir()
    destination.mkdir()
    output, sidecar = export.output_paths(str(destination / 'clip.mp4'), fmt)
    names = ['synth_0001.mp4'] if fmt == 'MP4' else ['frame_0001.png', 'frame_0002.png']
    for name in names:
        (render / name).write_bytes(b'new ' + name.encode())
    return dict(temp=str(render), output=output, format=fmt, sidecar_path=sidecar,
                sidecar=dict(format=fmt, output=Path(output).name, frames=2))


def stage_and_publish(export, job):
    export._stage_sidecar(job)
    export._finish_outputs(job)


def previous_outputs(job):
    output = Path(job['output'])
    if job['format'] == 'MP4':
        output.write_bytes(b'original MP4')
    else:
        output.mkdir()
        for name in ('frame_0001.png', 'frame_0002.png', 'frame_0003.png', 'notes.txt'):
            (output / name).write_bytes(b'original ' + name.encode())
    Path(job['sidecar_path']).write_text(json.dumps(dict(format=job['format'], frames=3)), encoding='utf-8')


def contents(directory):
    return {path.relative_to(directory).as_posix(): path.read_bytes() if path.is_file() else None
            for path in directory.rglob('*')}


def sidecar_scene(export, monkeypatch, schedule, readout_ms):
    render = SimpleNamespace(resolution_x=160, resolution_y=90, resolution_percentage=100, engine='BLENDER_EEVEE')
    settings = SimpleNamespace(rolling_shutter_ms=readout_ms, camera_label='下视')
    monkeypatch.setattr(export.synth, 'current_plan', lambda scene: schedule)
    monkeypatch.setattr(export.synth, 'aspect_of', lambda scene: schedule['aspect'])
    monkeypatch.setattr(export, '_settings_dict', lambda settings: vars(settings).copy())
    monkeypatch.setattr(export, '_gpu_renderer', lambda: 'test')
    return SimpleNamespace(render=render, wfrl_synth=settings)


@pytest.mark.parametrize(('joined', 'fmt'), [(False, 'MP4'), (True, 'PNG')], ids=['plain', 'joined'])
def test_streamed_sidecar_matches_materialized_json(export, tmp_path, monkeypatch, joined, fmt):
    planning = export.planning
    config = planning.PlanConfig(fps=25, length_mode='DURATION', duration_s=.8, lead_in_s=.12,
                                 level=.75, tip_sway=.02, climb=True)
    schedule = planning.build_plan(config)
    if joined:
        config.level = 4
        schedule = planning.concat_plans([schedule, planning.build_plan(config)])
        for segment, readout in zip(schedule['segments'], (0, 50)):
            segment['settings'] = dict(rolling_shutter_ms=readout)
    scene = sidecar_scene(export, monkeypatch, schedule, 30)
    job = staged_job(export, tmp_path, fmt)
    if fmt == 'PNG':
        for number in range(1, schedule['frames'] + 1):
            (Path(job['temp']) / f'frame_{number:04d}.png').touch()

    reference = export.sidecar(scene, job['output'], fmt)
    reference['frames_state'] = list(export.frame_records(schedule, 160, 90, schedule['aspect'], 30))
    assert {row['visible'] for row in reference['frames_state']} == {False, True}
    reference_path = tmp_path / 'materialized.json'
    export.atomic_json.write_json(reference_path, reference)

    outline = Mock(wraps=export.geometry.exposure_outline)
    monkeypatch.setattr(export.geometry, 'exposure_outline', outline)
    job['sidecar'] = export.sidecar(scene, job['output'], fmt)
    prepared_calls = outline.call_count
    stage_and_publish(export, job)
    published = json.loads(Path(job['sidecar_path']).read_bytes())
    expected = json.loads(reference_path.read_bytes())
    # Encoding the parsed objects also compares key order and JSON number types.
    assert json.dumps(published, allow_nan=False) == json.dumps(expected, allow_nan=False)
    assert prepared_calls == 0
    assert outline.call_count == schedule['frames']


def test_long_sidecar_peak_memory(export, tmp_path, monkeypatch, record_property):
    config = export.planning.PlanConfig(length_mode='DURATION', duration_s=600, fps=25)
    schedule = export.planning.build_plan(config)
    assert schedule['frames'] == 15000
    scene = sidecar_scene(export, monkeypatch, schedule, 0)
    job = staged_job(export, tmp_path, 'MP4')

    def peak_bytes(materialize):
        tracemalloc.start()
        try:
            sidecar = export.sidecar(scene, job['output'], job['format'])
            if materialize:
                sidecar['frames_state'] = list(sidecar['frames_state'])
                export.atomic_json.write_json(tmp_path / 'materialized.json', sidecar)
            else:
                job['sidecar'] = sidecar
                stage_and_publish(export, job)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    materialized = peak_bytes(True)
    streamed = peak_bytes(False)
    record_property('materialized_peak_bytes', materialized)
    record_property('streamed_peak_bytes', streamed)
    assert streamed * 2 < materialized, (streamed, materialized)


@pytest.mark.parametrize(('last_rows', 'error', 'message'), [
    ([{'frame': 2, 'time_s': float('nan')}], ValueError, 'JSON'),
    ([], RuntimeError, '标注'),
    ([{'frame': 2}, {'frame': 3}], RuntimeError, '标注'),
])
def test_invalid_frame_stream_preserves_previous_outputs(export, tmp_path, last_rows, error, message):
    job = staged_job(export, tmp_path, 'MP4')
    previous_outputs(job)
    path = Path(job['sidecar_path'])
    before = contents(path.parent)
    job['sidecar']['frames_state'] = iter([{'frame': 1}, *last_rows])
    with pytest.raises(error, match=message):
        stage_and_publish(export, job)
    assert contents(path.parent) == before


@pytest.mark.parametrize(('missing', 'extra'), [
    ('frame_0002.png', None), (None, 'frame_0004.png'), ('frame_0002.png', 'frame_2.png'),
], ids=['missing', 'extra', 'wrong-padding'])
def test_png_frame_mismatch_preserves_previous_export_and_allows_retry(export, tmp_path, monkeypatch,
                                                                      missing, extra):
    class Scene(dict):
        render = Mock()

    scene = Scene()
    path, output = tmp_path / 'clip.json', tmp_path / 'clip_frames'
    previous_outputs(dict(format='PNG', output=output, sidecar_path=path))
    before = contents(tmp_path)
    names = {'frame_0001.png', 'frame_0002.png', 'frame_0003.png'}
    metadata = dict(format='PNG', output=output.name, frames=3, frames_state=[{'frame': n} for n in (1, 2, 3)])
    monkeypatch.setattr(export.tempfile, 'tempdir', str(tmp_path))
    rename = Mock(wraps=os.rename)
    monkeypatch.setattr(export.os, 'rename', rename)

    def publish(staged_names):
        with export._job(scene, str(path), 'PNG') as job:
            job['sidecar'] = dict(metadata, frames_state=iter(metadata['frames_state']))
            for name in staged_names:
                (Path(job['temp']) / name).write_bytes(b'new ' + name.encode())
            stage_and_publish(export, job)

    staged = names.copy()
    if missing:
        staged.remove(missing)
    if extra:
        staged.add(extra)
    with pytest.raises(RuntimeError) as raised:
        publish(staged)
    message = str(raised.value)
    if missing:
        assert '缺失' in message and missing in message
    if extra:
        assert '多余' in message and extra in message
    rename.assert_not_called()
    assert not scene['wfrl_down_synth_export_ok'] and message in scene['wfrl_down_synth_export']
    assert not export.busy() and contents(tmp_path) == before

    publish(names)
    assert scene['wfrl_down_synth_export_ok'] and not export.busy()
    assert json.loads(path.read_bytes()) == metadata
    assert contents(output) == {**{name: b'new ' + name.encode() for name in names}, 'notes.txt': b'original notes.txt'}


def test_png_mismatch_report_uses_planned_numbers_and_limits_list_length(export, tmp_path, monkeypatch):
    job = staged_job(export, tmp_path, 'PNG')
    job['sidecar'].update(frames=10099, frames_state=({'frame': n} for n in range(1, 10100)))
    actual = {f'frame_{n:04d}.png' for n in range(1, 10000)}
    actual.update(('frame_00001.png', 'frame_00002.png'))
    entries = (SimpleNamespace(name=name, is_file=lambda: True) for name in actual)
    monkeypatch.setattr(Path, 'glob', lambda directory, pattern: entries)
    with pytest.raises(RuntimeError) as raised:
        stage_and_publish(export, job)
    message = str(raised.value)
    assert '缺失' in message and 'frame_10000.png' in message and 'frame_10099.png' not in message
    assert '多余' in message and 'frame_00001.png' in message and 'frame_00002.png' in message
    assert '共 100' in message and len(message) < 500


@pytest.mark.parametrize('rows', [[{'frame': 1}], [{'frame': 1}, {'frame': 2, 'tip_px': object()}]],
                         ids=['too-few', 'not-serializable'])
def test_annotation_error_is_reported_before_the_first_frame_renders(export, tmp_path, monkeypatch, rows):
    job = staged_job(export, tmp_path, 'MP4')
    previous_outputs(job)
    destination = Path(job['output']).parent
    before = contents(destination)
    monkeypatch.setattr(export.synth, 'validate', lambda scene: (True, ''))
    monkeypatch.setattr(export.synth, 'rebuild_plan', lambda scene: {})
    for name in ('prepare_backgrounds', 'apply_look'):
        monkeypatch.setattr(export.synth, name, Mock())
    monkeypatch.setattr(export, 'sidecar', lambda *args: dict(job['sidecar'], frames_state=iter(rows)))
    temporary = tmp_path / 'temporary'
    temporary.mkdir()
    monkeypatch.setattr(export.tempfile, 'mkdtemp', lambda **kwargs: str(temporary))
    render = export.bpy.ops.render.render
    ok, message = export.start(Mock(), MagicMock(), job['output'], 'MP4')
    assert not ok and ('标注' in message or 'JSON' in message)
    render.assert_not_called()
    assert not export.busy() and not temporary.exists() and contents(destination) == before


def test_png_rejects_duplicate_frame_annotations(export, tmp_path):
    job = staged_job(export, tmp_path, 'PNG')
    job['sidecar']['frames_state'] = [{'frame': 1}, {'frame': 1}]
    with pytest.raises(RuntimeError, match='标注'):
        stage_and_publish(export, job)
    assert not contents(Path(job['output']).parent)


@pytest.mark.parametrize('fmt', ['MP4', 'PNG'])
@pytest.mark.parametrize('failure', ['backup', 'media', 'json'])
def test_publish_failure_restores_previous_outputs(export, tmp_path, monkeypatch, fmt, failure):
    job = staged_job(export, tmp_path, fmt)
    job['sidecar']['frames_state'] = [{'frame': 1}, {'frame': 2}]
    previous_outputs(job)
    path = Path(job['sidecar_path'])
    before = contents(path.parent)
    error = OSError(f'{failure} failed')
    if failure == 'media':
        move = export.shutil.move

        def fail_move(source, target):
            if target.name in ('clip.mp4', 'frame_0002.png'):
                target.write_bytes(b'partial move')
                raise error
            return move(source, target)

        monkeypatch.setattr(export.shutil, 'move', fail_move)
    elif failure == 'json':
        replace = export.os.replace

        def fail_replace(source, target):
            if target == path:
                raise error
            return replace(source, target)

        monkeypatch.setattr(export.os, 'replace', fail_replace)
    else:
        rename = export.os.rename

        def fail_backup(source, target):
            if source == path:
                raise error
            return rename(source, target)

        monkeypatch.setattr(export.os, 'rename', fail_backup)
    with pytest.raises(OSError) as raised:
        stage_and_publish(export, job)
    assert raised.value is error
    assert contents(path.parent) == before


@pytest.mark.parametrize('fmt', ['MP4', 'PNG'])
def test_same_format_replaces_media_and_sidecar_together(export, tmp_path, fmt):
    job = staged_job(export, tmp_path, fmt)
    previous_outputs(job)
    stage_and_publish(export, job)
    path = Path(job['sidecar_path'])
    files = contents(path.parent)
    assert json.loads(files.pop('clip.json')) == job['sidecar']
    if fmt == 'MP4':
        assert files == {'clip.mp4': b'new synth_0001.mp4'}
    else:
        assert files == {'clip_frames': None, 'clip_frames/frame_0001.png': b'new frame_0001.png',
                         'clip_frames/frame_0002.png': b'new frame_0002.png',
                         'clip_frames/notes.txt': b'original notes.txt'}


@pytest.mark.parametrize('submit', ['plain', 'recording'])
@pytest.mark.parametrize('previous', ['MP4', 'PNG'])
def test_cross_format_rejected_before_render(export, frontend_module, stub_module, monkeypatch, tmp_path,
                                             submit, previous):
    job = staged_job(export, tmp_path, previous)
    stage_and_publish(export, job)
    path = Path(job['sidecar_path'])
    before = contents(path.parent)
    stub_module('bpy_extras.io_utils', ExportHelper=type('ExportHelper', (), {}))
    recorder = frontend_module('wfrl_blender.down_synth.recorder')
    scene = SimpleNamespace(session_uid=1, wfrl_synth=None, get=lambda key: None)
    monkeypatch.setattr(export.synth, 'validate', lambda scene: (True, ''))
    monkeypatch.setattr(export.synth, 'rebuild_plan', lambda scene: {})
    monkeypatch.setattr(recorder, 'snapshots', lambda scene: [{}])
    monkeypatch.setattr(recorder, 'build_plan', lambda *args: dict(frames=1))
    monkeypatch.setattr(export.synth, 'settings_dict', lambda settings: {})
    render = Mock()
    monkeypatch.setattr(export, '_render', render)
    fmt = 'PNG' if previous == 'MP4' else 'MP4'
    start = export.start if submit == 'plain' else recorder.export_recording
    ok, message = start(None, scene, str(path.with_suffix('.mp4')), fmt)
    assert not ok and '请更换文件名' in message
    render.assert_not_called()
    assert not export.busy() and contents(path.parent) == before


@pytest.mark.parametrize(('metadata', 'alternate'), [
    (b'{"format":"PNG"}', False), (b'{}', False), (b'{', False),
    (b'{"format":"MP4"}', True), (None, True),
])
def test_conflicting_sidecar_or_alternate_media_reserves_stem(export, tmp_path, metadata, alternate):
    path = tmp_path / 'clip.json'
    if metadata is not None:
        path.write_bytes(metadata)
    if alternate:
        (tmp_path / 'clip_frames').mkdir()
    with pytest.raises(ValueError, match='请更换文件名'):
        with export._job(None, str(tmp_path / 'clip.mp4'), 'MP4'):
            pytest.fail('render job started')


def test_failed_new_png_publication_removes_frames_directory(export, tmp_path, monkeypatch):
    job = staged_job(export, tmp_path, 'PNG')
    path = Path(job['sidecar_path'])
    replace = export.os.replace

    def fail_replace(source, destination):
        if destination == path:
            raise OSError('sidecar failed')
        return replace(source, destination)

    monkeypatch.setattr(export.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='sidecar failed'):
        stage_and_publish(export, job)
    assert not contents(path.parent)


def test_publish_rechecks_annotation_created_during_render(export, tmp_path):
    job = staged_job(export, tmp_path, 'MP4')
    path = Path(job['sidecar_path'])
    export._check_output_format(path, 'MP4')
    (path.parent / 'other_frames').mkdir()
    path.write_bytes(b'{"format":"MP4","output":"other_frames"}')
    before = contents(path.parent)
    with pytest.raises(ValueError, match='请更换文件名'):
        stage_and_publish(export, job)
    assert contents(path.parent) == before


def test_unrestored_backup_survives_rollback_failure(export, tmp_path, monkeypatch):
    job = staged_job(export, tmp_path, 'MP4')
    previous_outputs(job)
    path, output = Path(job['sidecar_path']), Path(job['output'])
    old_json, old_media = path.read_bytes(), output.read_bytes()
    rename, replace = export.os.rename, export.os.replace

    def fail_restore(source, target):
        if target == output and Path(source).name == output.name:
            raise PermissionError('media restore blocked')
        return rename(source, target)

    def fail_sidecar(source, target):
        if target == path:
            raise OSError('sidecar failed')
        return replace(source, target)

    monkeypatch.setattr(export.os, 'rename', fail_restore)
    monkeypatch.setattr(export.os, 'replace', fail_sidecar)
    with pytest.raises(RuntimeError, match='media restore blocked') as raised:
        stage_and_publish(export, job)
    backup_dir, = (entry for entry in path.parent.iterdir() if entry.is_dir())
    assert str(backup_dir) in str(raised.value)
    assert path.read_bytes() == old_json and not output.exists()
    assert (backup_dir / output.name).read_bytes() == old_media
