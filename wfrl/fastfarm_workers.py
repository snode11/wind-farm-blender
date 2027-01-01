"""Local sampler requests and independently launched FAST.Farm sampler processes."""
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from multiprocessing.connection import Client, Listener, wait
from pathlib import Path

import numpy as np

from wfrl.blender_bridge.formal_process import OwnedProcesses
from wfrl.mpi_runtime import launcher_environment
from wfrl.sampling_errors import NonFiniteSampleError


class LocalSampler:
    """Run the sampler protocol directly in the process that owns the driver."""

    def __init__(self, sampler_factory, schedule_factory, progress=None):
        self.factory = sampler_factory
        self.schedule = schedule_factory
        self.progress = progress
        self.sampler = None

    def dispatch(self, command, payload):
        if command == "spawn":
            config, options = payload
            self.sampler = self.factory(**options, wind_schedule=self.schedule(config),
                                        progress=self.progress)
            sampler = self.sampler
            spec = {key: getattr(sampler, key) for key in (
                "n", "obs_dim", "act_dim", "state_dim", "act_low", "act_high",
                "obs_keys", "obs_duty", "duty_penalty")}
            if sampler.obs_duty:
                spec["obs_duty_limit"] = sampler.obs_duty_limit
            return spec, sampler.obs()
        if command == "new_episode":
            return self.sampler.new_episode()
        if command == "step":
            obs, reward, truncated, measurement = self.sampler.step(payload)
            raw = getattr(self.sampler.shaper, "records", {}).get("raw_last")
            return (obs, reward, truncated, np.nan if raw is None else raw,
                    np.sum(measurement["power"]), self.sampler.u_inf)
        if command == "snapshot":
            from wfrl.training_integrity import shaper_state
            return self.sampler.episode, self.sampler.n_spawns, shaper_state(self.sampler.shaper)
        if command == "close":
            self.close()
            return None
        raise ValueError(f"Unknown sampler request {command!r}")

    def exchange(self, command, requests):
        return [self.dispatch(command, payload) for _, payload in requests]

    def close(self):
        if self.sampler is not None:
            self.sampler.close()
            self.sampler = None


_TOKEN = "WFRL_FASTFARM_WORKER_TOKEN"
_CONNECT_TIMEOUT_ENV = "WFRL_SAMPLER_CONNECT_TIMEOUT"
_CONNECT_TIMEOUT_SECONDS = 60.0
_CANCEL_GRACE_SECONDS = 5.0


def _connect_timeout():
    """Seconds all workers share to connect, counted from the end of the launches."""
    text = os.environ.get(_CONNECT_TIMEOUT_ENV)
    if text is None:
        return _CONNECT_TIMEOUT_SECONDS
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"{_CONNECT_TIMEOUT_ENV} must be a positive number of seconds: {text!r}")
    return value


def _worker_command(mpi, address, seed):
    argv = [sys.executable, "-m", "wfrl.fastfarm_workers", address, str(seed)]
    if mpi:
        launcher = shutil.which(os.environ.get("WFCRL_MPIEXEC") or "mpiexec")
        if not launcher:
            raise RuntimeError("Parallel FAST.Farm requires an executable WFCRL_MPIEXEC or mpiexec")
        argv = [launcher, "-n", "1", *argv]
    return argv


class _CleanupError(RuntimeError):
    def __init__(self, failures):
        self.failures = failures
        details = "\n".join(f"{item}: {error!r}" for item, error in failures)
        super().__init__(f"Sampler pool cleanup failed:\n{details}")


class SamplerPool:
    """One authenticated local connection per worker, with ordered batch replies."""

    def __init__(self, n_envs, *, mpi, seed, cancel_requested=None):
        connect_timeout = _connect_timeout()
        self._cancel_requested = cancel_requested
        self.owners = []
        self.connections = {}
        self.directory = tempfile.TemporaryDirectory(prefix="wfrl-")
        self._close_sent = set()
        self._closed_connections = set()
        self._reaped_owners = set()
        self._directory_cleaned = False
        self._aborted = False
        self.closed = False
        try:
            env = launcher_environment()
            env.setdefault("OMP_NUM_THREADS", "1")
            addresses = []
            for index in range(n_envs):
                owner = OwnedProcesses(env_key=_TOKEN)
                self.owners.append(owner)
                address = (rf"\\.\pipe\wfrl-{owner.token}" if os.name == "nt" else
                           str(Path(self.directory.name) / str(index)))
                addresses.append(address)
                worker_seed = (seed + index) % 2**32
                owner.start(_worker_command(mpi, address, worker_seed), env=env,
                            cwd=Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL)
            connect_deadline = time.monotonic() + connect_timeout
            for index, address in enumerate(addresses):
                owner = self.owners[index]
                while owner.process.poll() is None:
                    if self._cancel_requested is not None and self._cancel_requested():
                        raise KeyboardInterrupt(f"Training cancelled waiting for sampler worker {index} to connect")
                    if time.monotonic() >= connect_deadline:
                        raise TimeoutError(f"Timed out waiting for sampler worker {index} to connect "
                                           f"({connect_timeout:g} seconds; set {_CONNECT_TIMEOUT_ENV} to allow more)")
                    try:
                        self.connections[index] = Client(address, authkey=owner.token.encode())
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(.025)
                else:
                    raise RuntimeError(f"Sampler worker {index} exited before connecting "
                                       f"(exit code {owner.process.returncode})")
        except BaseException as exc:
            self._abort(exc)
            raise

    def exchange(self, command, requests):
        requests = list(requests)
        unresponsive = ()
        try:
            pending = {}
            for index, payload in requests:
                connection = self.connections[index]
                try:
                    connection.send((command, payload))
                except OSError as exc:
                    raise RuntimeError(f"Sampler worker {index} disconnected before {command}") from exc
                if command == "close":
                    self._close_sent.add(index)
                pending[connection] = index
            results = {}
            cancel_deadline = None
            while pending:
                timeout = .25
                if self._cancel_requested is not None and self._cancel_requested():
                    now = time.monotonic()
                    if cancel_deadline is None:
                        cancel_deadline = now + _CANCEL_GRACE_SECONDS
                    timeout = min(timeout, max(0., cancel_deadline - now))
                if command in ("spawn", "new_episode"):
                    # Remember live solver PIDs even if MPI later reparents a rank.
                    for index in pending.values():
                        self.owners[index].alive()
                for connection in wait(pending, timeout=timeout):
                    index = pending.pop(connection)
                    try:
                        ok, value = connection.recv()
                    except (EOFError, OSError) as exc:
                        raise RuntimeError(f"Sampler worker {index} disconnected during {command}") from exc
                    if not ok:
                        if isinstance(value, dict) and value.get("error") == "non_finite_sample":
                            raise NonFiniteSampleError(
                                f"Sampler worker {index} failed during {command}: {value['message']}\n"
                                f"{value['traceback']}")
                        raise RuntimeError(f"Sampler worker {index} failed during {command}:\n{value}")
                    if command in ("spawn", "new_episode"):
                        self.owners[index].alive()
                    results[index] = value
                for index, owner in enumerate(self.owners):
                    if (command == "close" and index in self._close_sent
                            and self.connections[index] not in pending):
                        continue
                    code = owner.process.poll()
                    if code is not None and not (
                            self.connections[index] in pending and self.connections[index].poll()):
                        raise RuntimeError(f"Sampler worker {index} exited during {command} (exit code {code})")
                if pending and cancel_deadline is not None and time.monotonic() >= cancel_deadline:
                    unresponsive = sorted(pending.values())
                    raise KeyboardInterrupt(f"Training cancelled waiting for {command} "
                                            f"from sampler workers {unresponsive}")
            return [results[index] for index, _ in requests]
        except BaseException as exc:
            self._abort(exc, unresponsive)
            raise

    def _reap(self):
        # MPI ranks can leave their launcher's process group. Signal only owned identities.
        pending = [index for index in range(len(self.owners)) if index not in self._reaped_owners]
        failures = []
        reported = set()
        for sig in (None, signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
            deadline = time.monotonic() + (10 if sig is None else 3)
            while pending:
                live = []
                for index in pending:
                    owner = self.owners[index]
                    try:
                        if not owner.alive():
                            if not self._aborted and owner.process.returncode:
                                code = owner.process.returncode
                                failure = RuntimeError(f"Sampler worker {index} exited with code {code}")
                                failures.append(("Worker exit status", failure))
                            self._reaped_owners.add(index)
                            continue
                        if sig is not None:
                            owner.signal(sig)
                    except BaseException as exc:
                        key = (index, type(exc))
                        if key not in reported:
                            reported.add(key)
                            failures.append((f"Sampler worker {index} process cleanup failed", exc))
                    live.append(index)
                pending = live
                sig = None  # Signal each live owner once per deadline.
                if not pending or time.monotonic() >= deadline:
                    break
                time.sleep(.05)
            if not pending:
                break
        for index in pending:
            failures.append((f"Sampler worker {index}", RuntimeError("process cleanup could not be confirmed")))
        if failures:
            raise _CleanupError(failures) from failures[0][1]

    def _finish(self):
        failures = []
        for index, connection in self.connections.items():
            if index in self._closed_connections:
                continue
            try:
                if not connection.closed:
                    connection.close()
                self._closed_connections.add(index)
            except BaseException as exc:
                failures.append((f"Sampler worker {index} connection close failed", exc))
        if len(self._reaped_owners) < len(self.owners):
            try:
                self._reap()
            except _CleanupError as exc:
                failures.extend(exc.failures)
            except BaseException as exc:
                failures.append(("Sampler process cleanup failed", exc))
        if not self._directory_cleaned:
            try:
                self.directory.cleanup()
                self._directory_cleaned = True
            except BaseException as exc:
                failures.append(("Sampler directory cleanup failed", exc))
        self.closed = (len(self._closed_connections) == len(self.connections)
                       and len(self._reaped_owners) == len(self.owners) and self._directory_cleaned)
        if failures:
            raise _CleanupError(failures) from failures[0][1]

    def _abort(self, error, unresponsive=()):
        self._aborted = True
        for index, connection in self.connections.items():
            if index in unresponsive or index in self._close_sent or index in self._closed_connections:
                continue
            try:
                connection.send(("close", None))
                self._close_sent.add(index)
            except BaseException as cleanup:
                error.add_note(f"Sampler worker {index} close request failed: {cleanup}")
        for index, owner in enumerate(self.owners):
            if index in self._reaped_owners:
                continue
            try:
                if index in unresponsive:
                    owner.signal(getattr(signal, "SIGKILL", signal.SIGTERM))
                elif owner.process is not None and (index not in self.connections
                                                    or owner.process.poll() is not None):
                    owner.signal(signal.SIGTERM)
            except BaseException as cleanup:
                error.add_note(f"Sampler worker {index} termination failed: {cleanup}")
        try:
            self._finish()
        except BaseException as cleanup:
            error.add_note(f"While aborting the sampler pool: {cleanup}")

    def close(self):
        if self.closed:
            return
        if not self._aborted:
            requests = [(index, None) for index in self.connections if index not in self._close_sent]
            if requests:
                self.exchange("close", requests)
        self._finish()


def main():
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    address, seed = sys.argv[1:]
    with Listener(address, authkey=os.environ[_TOKEN].encode()) as listener, listener.accept() as conn:
        import torch
        from scripts.train.train_fastfarm import FastFarmSampler, training_wind_schedule
        random.seed(int(seed))
        np.random.seed(int(seed))
        torch.manual_seed(int(seed))
        host = LocalSampler(FastFarmSampler, training_wind_schedule)
        try:
            while True:
                try:
                    command, payload = conn.recv()
                except EOFError:
                    break
                try:
                    result = host.dispatch(command, payload)
                except NonFiniteSampleError as exc:
                    conn.send((False, {"error": "non_finite_sample", "message": str(exc),
                                       "traceback": traceback.format_exc()}))
                    raise
                except BaseException:
                    conn.send((False, traceback.format_exc()))
                    raise
                conn.send((True, result))
                if command == "close":
                    break
        finally:
            host.close()


if __name__ == "__main__":
    main()
