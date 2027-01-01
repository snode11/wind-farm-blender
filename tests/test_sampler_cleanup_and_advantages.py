import signal
from types import SimpleNamespace

import pytest
import torch

from wfrl import fastfarm_workers as workers, mappo_central


def test_reap_retries_failed_workers_and_bounds_errors(monkeypatch):
    clock = [0.]
    monkeypatch.setattr(workers, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda dt: clock.__setitem__(0, clock[0] + dt)))
    signals = []

    def send(sig):
        signals.append(sig)
        if sig == signal.SIGTERM:
            raise PermissionError("term")

    def unavailable():
        raise PermissionError(f"process lookup at {clock[0]}")

    pool = workers.SamplerPool.__new__(workers.SamplerPool)
    pool._aborted = True
    pool._reaped_owners = set()
    pool.owners = [SimpleNamespace(alive=lambda: signal.SIGKILL not in signals, signal=send),
                   SimpleNamespace(alive=unavailable)]
    with pytest.raises(workers._CleanupError) as error:
        pool._reap()
    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert pool._reaped_owners == {0}
    failures = error.value.failures
    assert sorted(where for where, exc in failures if isinstance(exc, PermissionError)) == [
        "Sampler worker 0 process cleanup failed", "Sampler worker 1 process cleanup failed"]
    assert len(failures) == 3
    assert "could not be confirmed" in str(failures[-1][1])


def test_single_agent_advantage_normalization():
    assert mappo_central._normalize_advantages(torch.tensor([[3.]])).item() == 0.
    batch = torch.tensor([[1.], [4.]])
    torch.testing.assert_close(mappo_central._normalize_advantages(batch),
                               (batch - batch.mean()) / (batch.std() + 1e-8))
