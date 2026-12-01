"""Deterministic SYNTH-only transport fixture, never a physics backend."""
import threading
import traceback
from types import SimpleNamespace


class FakeTrainer:
    def __init__(self, scene, on_snapshot, **options):
        self.scene, self.callback = scene, on_snapshot
        self._stop = threading.Event()
        self._thread = None
        self.error = None
        self.runtime = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        def run():
            try:
                step = 0
                while not self._stop.is_set():
                    n = len(self.scene.turbines)
                    self.callback(SimpleNamespace(step=step, ctx={'t':step*.1},
                        measure={'yaw':[step%30]*n, 'pitch':[2.]*n, 'rotor_speed':[8.]*n,
                                 'power':[2.]*n}, farm_power=2.*n, reward=.5, events=[]))
                    step += 1
                    self._stop.wait(.1)
            except Exception:
                self.error = traceback.format_exc()
        self._thread=threading.Thread(target=run, name='wfrl-fake', daemon=True)
        self._thread.start()
    def stop(self, timeout=120):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
