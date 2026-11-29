"""Local sampler requests and independently launched FAST.Farm sampler processes."""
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
            raw = getattr(self.sampler.shaper, "raw", None)
            return (obs, reward, truncated, raw[-1] if raw else np.nan,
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


def _worker_command(mpi, address, seed):
    argv = [sys.executable, "-m", "wfrl.fastfarm_workers", address, str(seed)]
    if mpi:
        launcher = shutil.which(os.environ.get("WFCRL_MPIEXEC") or "mpiexec")
        if not launcher:
            raise RuntimeError("Parallel FAST.Farm requires an executable WFCRL_MPIEXEC or mpiexec")
        argv = [launcher, "-n", "1", *argv]
    return argv


class SamplerPool:
    """One authenticated local connection per worker, with ordered batch replies."""

    def __init__(self, n_envs, *, mpi, seed):
        self.owners = []
        self.connections = {}
        self.directory = tempfile.TemporaryDirectory(prefix="wfrl-")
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
            for index, address in enumerate(addresses):
                owner = self.owners[index]
                while owner.process.poll() is None:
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
        try:
            pending = {}
            for index, payload in requests:
                connection = self.connections[index]
                try:
                    connection.send((command, payload))
                except OSError as exc:
                    raise RuntimeError(f"Sampler worker {index} disconnected before {command}") from exc
                pending[connection] = index
            results = {}
            while pending:
                if command in ("spawn", "new_episode"):
                    # Remember live solver PIDs even if MPI later reparents a rank.
                    for index in pending.values():
                        self.owners[index].alive()
                for connection in wait(pending, timeout=.25):
                    index = pending.pop(connection)
                    try:
                        ok, value = connection.recv()
                    except (EOFError, OSError) as exc:
                        raise RuntimeError(f"Sampler worker {index} disconnected during {command}") from exc
                    if not ok:
                        raise RuntimeError(f"Sampler worker {index} failed during {command}:\n{value}")
                    if command in ("spawn", "new_episode"):
                        self.owners[index].alive()
                    results[index] = value
                for index, owner in enumerate(self.owners):
                    if command == "close" and index in results:
                        continue
                    code = owner.process.poll()
                    if code is not None and not (
                            self.connections[index] in pending and self.connections[index].poll()):
                        raise RuntimeError(f"Sampler worker {index} exited during {command} (exit code {code})")
            return [results[index] for index, _ in requests]
        except BaseException as exc:
            self._abort(exc)
            raise

    def _reap(self):
        # MPI ranks can leave their launcher's process group. Signal only owned identities.
        for sig in (None, signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
            if sig is not None:
                for owner in self.owners:
                    if owner.alive():
                        owner.signal(sig)
            deadline = time.monotonic() + (10 if sig is None else 3)
            while any(owner.alive() for owner in self.owners):
                if time.monotonic() >= deadline:
                    break
                time.sleep(.05)
            else:
                return
        raise RuntimeError("Sampler worker process cleanup could not be confirmed")

    def _finish(self):
        self.closed = True
        for connection in self.connections.values():
            connection.close()
        try:
            self._reap()
        finally:
            self.directory.cleanup()

    def _abort(self, error):
        # A busy peer receives close after its outstanding request, or EOF on reply.
        for connection in self.connections.values():
            try:
                connection.send(("close", None))
            except OSError:
                pass
        for index, owner in enumerate(self.owners):
            if owner.process is not None and (index not in self.connections or owner.process.poll() is not None):
                try:
                    owner.signal(signal.SIGTERM)
                except OSError as cleanup:
                    error.add_note(f"Sampler worker {index} termination failed: {cleanup}")
        try:
            self._finish()
        except BaseException as cleanup:
            error.add_note(f"Sampler worker cleanup failed: {cleanup}")

    def close(self):
        if self.closed:
            return
        self.exchange("close", ((i, None) for i in self.connections))
        self._finish()
        for index, owner in enumerate(self.owners):
            if owner.process.returncode:
                raise RuntimeError(f"Sampler worker {index} exited with code {owner.process.returncode}")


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
