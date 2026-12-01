from dataclasses import dataclass
import json

import numpy as np
import pytest

from wfrl.blender_bridge import messages
from wfrl.blender_bridge.snapshot_adapter import json_value


def test_snapshot_arrays_become_independent_json_values():
    @dataclass
    class Reading:
        components: np.ndarray
        supported: np.bool_

    components = np.array([[3, 4], [5, 6]], dtype=np.int16)
    encoded = json_value(({7: Reading(components, np.bool_(True))}, None))
    components[:] = -1
    assert json.loads(json.dumps(encoded, allow_nan=False)) == [
        {"7": {"components": [[3, 4], [5, 6]], "supported": True}}, None,
    ]


@pytest.mark.parametrize("value", [np.nan, -np.inf, np.array([1 + 2j])])
def test_snapshot_rejects_invalid_numeric_leaves(value):
    with pytest.raises(ValueError):
        json_value({"samples": [value]})


def test_diagnostics_remain_bounded_and_encodable():
    limit = messages.MAX_DIAGNOSTIC_CHARS
    assert messages.bounded_diagnostic("風" * limit) == "風" * limit
    assert messages.bounded_diagnostic(" \t\n").strip()
    diagnostic = messages.bounded_diagnostic("風\ud800" + "x" * limit)
    assert diagnostic.startswith("風") and diagnostic.endswith("...")
    assert len(diagnostic) <= limit
    assert diagnostic.encode("utf-8").decode("utf-8") == diagnostic


def progress_record():
    return dict(run_id="run", record_kind="progress", mode="formal_training",
                step=3, agent_step=9, iteration=1, phase="sampling",
                timestamp={"value": 100., "timebase": "unix_seconds"},
                source_age_seconds=0., stale_after_seconds=30., stats={})


def test_jsonl_progress_retains_distinct_control_and_agent_steps():
    payload = progress_record()
    validated = messages.validate_training_stats_payload(json.loads(json.dumps(payload)))
    assert validated == payload


@pytest.mark.parametrize("changes", [
    {"timestamp": {"value": 100., "timebase": "simulation_seconds"}},
    {"agent_step": True}, {"step": 2**53}, {"source_age_seconds": -1.},
    {"stale_after_seconds": 2.}, {"stats": {"mean_power": 0.}},
    {"record_kind": "iteration_stats"},
])
def test_jsonl_reader_rejects_invalid_training_records(changes):
    with pytest.raises(messages.ProtocolError):
        messages.validate_training_stats_payload({**progress_record(), **changes})


def test_iteration_statistics_keep_unsupported_channels_explicit_and_validate_power_units():
    stats = {}
    for name, value in (("mean_power", 1.5), ("mean_reward", .25), ("value_loss", .05),
                        ("explained_variance", .75), ("episode_return", None), ("learning_rate", None)):
        stats[name] = dict(value=value, validity="unsupported" if value is None else "valid",
                           error="No source value" if value is None else None,
                           unit="MW" if name == "mean_power" else "", fidelity="EXPORTED",
                           provenance={"file": "progress.jsonl", "channel": name},
                           source_age_seconds=0., stale_after_seconds=30.)
    payload = {**progress_record(), "record_kind": "iteration_stats", "phase": "updating",
               "stats": stats}
    assert messages.validate_training_stats_payload(payload) == payload
    stats["mean_power"]["unit"] = "W"
    with pytest.raises(messages.ProtocolError, match="MW"):
        messages.validate_training_stats_payload(payload)
