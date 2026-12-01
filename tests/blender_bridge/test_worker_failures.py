"""Worker startup and cleanup retain the original failure and close resources."""
import io
from pathlib import Path
import shutil
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from wfrl.blender_bridge import isolated_trainer
from wfrl.blender_bridge.backend_session import BackendSession
from wfrl.blender_bridge.isolated_trainer import IsolatedTrainer
from wfrl.blender_bridge.floris_session import FlorisDemoSession
from wfrl.scene.schema import load_scene
from test_floris_session import Driver, scene


@pytest.mark.parametrize('failure', ['scene', 'listener', 'launcher'])
def test_isolated_start_failure_releases_directory_and_listener(monkeypatch, failure):
    trainer = IsolatedTrainer(load_scene('scenes/turb3_ctrl3.yaml'), lambda snapshot: None)
    directory = tempfile.TemporaryDirectory()
    monkeypatch.setattr(isolated_trainer, 'tempfile', SimpleNamespace(TemporaryDirectory=lambda **_: directory))
    listener = Mock()
    monkeypatch.setattr(isolated_trainer.socket, 'socket', Mock(return_value=listener))
    original = ValueError('startup failed')
    if failure == 'scene':
        monkeypatch.setattr('wfrl.scene.schema.dump_scene', Mock(side_effect=original))
    elif failure == 'listener':
        listener.bind.side_effect = original
    else:
        monkeypatch.setattr(trainer, '_worker_command', Mock(side_effect=original))
    try:
        with pytest.raises(ValueError, match='startup failed') as caught:
            trainer.start()
        assert caught.value is original
        assert not Path(directory.name).exists()
        assert trainer._directory is None and trainer._listener is None
        if failure != 'scene':
            listener.close.assert_called_once_with()
        assert not trainer.running
    finally:
        directory.cleanup()


@pytest.mark.parametrize('cleanup_fails', [False, True])
def test_isolated_reader_preserves_worker_error_and_closes_stream(monkeypatch, cleanup_fails):
    trainer = IsolatedTrainer(None, lambda snapshot: None)
    stream = io.StringIO('{"kind":"error","message":"primary worker failure"}\ninvalid json\n')
    connection = Mock()
    connection.makefile.return_value = stream
    trainer._process = Mock(poll=lambda: None)
    listener = trainer._listener = Mock(accept=lambda: (connection, None))
    monkeypatch.setattr(trainer, '_group_alive', lambda: False)
    if cleanup_fails:
        monkeypatch.setattr(trainer, '_cleanup', Mock(side_effect=OSError('files cleanup failed')))
    trainer._read()
    assert trainer.error.startswith('primary worker failure')
    assert 'transport' in trainer.error
    if cleanup_fails:
        assert 'files cleanup failed' in trainer.error
    assert stream.closed
    connection.close.assert_called_once_with()
    listener.close.assert_called_once_with()
    assert trainer._listener is None and trainer._connection is None


def test_floris_cleanup_preserves_original_model_failure():
    class FailingDriver(Driver):
        def step(self, delta):
            raise ValueError('primary model failure')

        def close(self, **kwargs):
            super().close(**kwargs)
            raise OSError('driver cleanup failed')

    trainer = FlorisDemoSession(scene(), frame_interval=0, driver_factory=FailingDriver)
    trainer.start()
    trainer._thread.join(1)
    assert not trainer.running
    assert trainer.error.startswith('primary model failure')
    assert 'driver cleanup failed' in trainer.error


@pytest.mark.parametrize('resource', ['directory', 'case', 'connection', 'listener'])
def test_isolated_cleanup_blocks_reset_until_stop_releases_resource(tmp_path, monkeypatch, resource):
    session = BackendSession()
    trainer = IsolatedTrainer(None, lambda snapshot: None)
    session._trainer = trainer
    directory = trainer._directory = tempfile.TemporaryDirectory(dir=tmp_path)
    marker = Path(directory.name) / 'config.json'
    marker.touch()
    case = tmp_path / '__simul__' / 'fastfarm' / 'owned'
    case.mkdir(parents=True)
    trainer._cases.add(str(case))
    monkeypatch.setattr(isolated_trainer, '__file__', str(tmp_path / 'wfrl/blender_bridge/isolated_trainer.py'))
    connection = Mock()
    connection.makefile.return_value = io.StringIO('')
    listener = trainer._listener = Mock(accept=lambda: (connection, None))
    trainer._process = Mock(poll=lambda: None, wait=lambda: 0)
    if resource == 'directory':
        cleanup = Mock(wraps=directory.cleanup)
        monkeypatch.setattr(directory, 'cleanup', cleanup)
    elif resource == 'case':
        worker_files = Mock(wraps=shutil)
        monkeypatch.setattr(isolated_trainer, 'shutil', worker_files)
        cleanup = worker_files.rmtree
    else:
        cleanup = connection.close if resource == 'connection' else listener.close
    cleanup.side_effect = PermissionError('resource busy')
    try:
        session.lifecycle('RUNNING')
        session._thread = trainer._thread = threading.Thread(target=trainer._read)
        trainer._thread.start()
        trainer._thread.join(2)
        session.tick()
        state = session.synchronization_state()
        assert state['run_status'] == 'FAILED' and not state['worker_alive']
        assert 'resource busy' in trainer.error
        assert not state['cleanup_confirmed']
        assert marker.is_file() == (resource == 'directory')
        assert case.is_dir() == (resource == 'case')
        with pytest.raises(ValueError, match='cleanup'):
            session.command(dict(command='run.reset'))
        with pytest.raises(RuntimeError, match='cleanup'):
            trainer.start()

        cleanup.side_effect = None
        session.command(dict(command='run.stop'))
        session._stop_worker.join(2)
        state = session.synchronization_state()
        assert state['run_status'] == 'FAILED' and state['cleanup_confirmed']
        assert not marker.exists() and not case.exists()
        assert connection.close.call_count == (2 if resource == 'connection' else 1)
        assert listener.close.call_count == (2 if resource == 'listener' else 1)
        session.command(dict(command='run.reset'))
        assert session.status == 'READY'
    finally:
        cleanup.side_effect = None
        directory.cleanup()
