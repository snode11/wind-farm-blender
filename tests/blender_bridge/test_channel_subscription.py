from unittest.mock import Mock, call

import pytest

from wfrl.blender_bridge.backend_session import BackendSession
from wfrl.blender_bridge.isolated_trainer import IsolatedTrainer


@pytest.mark.parametrize("status", ["RUNNING", "PAUSED"])
def test_channel_change_is_visible_before_next_snapshot(status):
    trainer = IsolatedTrainer(scene=None, on_snapshot=None)
    trainer._channels = [["lidar", "lidar", "SYNTH", True, "fixture"]]
    trainer._send = Mock()
    session = BackendSession()
    session.status = status
    session._trainer = trainer
    for enabled in (False, True):
        session.command(dict(command="channel.set", arguments=dict(topic="lidar", enabled=enabled)))
        payload, = [data for kind, data in session.poll() if kind == "lifecycle"]
        assert payload["channel_states"]["lidar"] is enabled
        assert payload["channel_table"][0][3] is enabled
        assert trainer._channels[0][3] is True
    assert trainer._send.call_args_list == [
        call("channel", topic="lidar", enabled=False), call("channel", topic="lidar", enabled=True)]
