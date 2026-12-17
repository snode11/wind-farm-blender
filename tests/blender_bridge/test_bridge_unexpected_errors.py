"""Unexpected exception types fail a command or run, never the Bridge process."""
from unittest.mock import Mock

from wfrl.blender_bridge.messages import FrameDecoder, encode_message
from test_disconnect_progress import scene
from test_reconnect import bridge, command, connected_owner, hello, receive  # noqa: F401


def run_start(session_id, sequence):
    return encode_message(dict(
        protocol_version=1, type='command', session_id=session_id, sequence=sequence,
        payload=dict(command='run.start', arguments=dict(mode='demo', options={}))))


def receive_all(peer):
    data = bytearray()
    while True:
        try:
            chunk = peer.recv(65536)
        except BlockingIOError:
            break
        if not chunk:
            break
        data.extend(chunk)
    return FrameDecoder().feed(bytes(data))


def test_unexpected_command_error_is_rejected_and_connection_survives(bridge, monkeypatch):
    server, listener, _ = bridge
    _, peer = connected_owner(server, listener)
    original = server.session.command
    monkeypatch.setattr(server.session, 'command', Mock(side_effect=KeyError('span_refined')))
    peer.sendall(command(server.session.session_id, 1))
    server.poll()
    rejected = receive(peer)
    assert rejected['type'] == 'error'
    assert rejected['payload']['code'] == 'COMMAND_REJECTED'
    assert rejected['payload']['command_sequence'] == 1
    assert rejected['payload']['message'] == "KeyError: 'span_refined'"
    assert not rejected['payload']['fatal']
    assert server.client is not None and not server.closed
    monkeypatch.setattr(server.session, 'command', original)
    peer.sendall(command(server.session.session_id, 2))
    server.poll()
    assert receive(peer)['type'] == 'lifecycle'
    assert server.guard.last_sequence == 2


def test_run_start_key_error_after_starting_fails_run_and_rejects_command(bridge):
    server, listener, _ = bridge
    session = server.session
    session.scene = scene()

    def factory(*args, **kwargs):
        raise KeyError('fps')

    session.trainer_factory = factory
    _, peer = connected_owner(server, listener)
    peer.sendall(run_start(session.session_id, 1))
    messages = []
    for _ in range(5):
        server.poll()
        messages += receive_all(peer)
    rejected = [m for m in messages if m['type'] == 'error']
    assert len(rejected) == 1
    assert rejected[0]['payload']['code'] == 'COMMAND_REJECTED'
    assert rejected[0]['payload']['message'] == "KeyError: 'fps'"
    statuses = [m['payload']['run_status'] for m in messages if m['type'] == 'lifecycle']
    assert statuses == ['STARTING', 'FAILED']
    assert session.status == 'FAILED'
    assert server.client is not None and not server.closed


def test_unexpected_tick_error_fails_run_once_and_server_keeps_polling(bridge, monkeypatch):
    server, listener, _ = bridge
    session = server.session
    session.lifecycle('RUNNING')
    session.poll()
    monkeypatch.setattr(session, '_advance', Mock(side_effect=AttributeError('trainer has no runtime')))
    for _ in range(3):
        server.poll()
    assert session.status == 'FAILED'
    assert session._lifecycle_reason == 'Backend tick failed: AttributeError: trainer has no runtime'
    assert not server.closed
    # The controller can still connect and learn about the failure.
    _, peer = connected_owner(server, listener)
    messages = []
    for _ in range(5):
        server.poll()
        messages += receive_all(peer)
    statuses = [m['payload']['run_status'] for m in messages if m['type'] == 'lifecycle']
    assert statuses == ['FAILED']
    assert server.client is not None


def test_tick_failure_is_reported_again_after_recovery(bridge, monkeypatch):
    server, _, _ = bridge
    session = server.session
    advance = Mock(side_effect=[RuntimeError('first'), None, RuntimeError('first')])
    monkeypatch.setattr(session, '_advance', advance)
    fail = Mock()
    monkeypatch.setattr(session, '_fail', fail)
    for _ in range(3):
        server.poll()
    assert fail.call_count == 2


def test_unexpected_error_during_handshake_drops_connection_only(bridge, monkeypatch):
    server, listener, _ = bridge
    original = server.session.synchronization_state
    monkeypatch.setattr(server.session, 'synchronization_state', Mock(side_effect=IndexError('no turbines')))
    _, peer = listener.connect()
    peer.sendall(hello())
    server.poll()
    assert server.client is None and not server.closed
    peer.close()
    monkeypatch.setattr(server.session, 'synchronization_state', original)
    connected_owner(server, listener)
    assert server.ready
