from __future__ import annotations

import queue
import threading
from typing import Optional

from .camera_collector import CameraCollector
from .reader_collector import ReaderCollector


class MultimodalManager:
    """
    Coordinates RFID and camera collectors to run concurrently.
    """

    def __init__(self, camera: CameraCollector, reader: ReaderCollector) -> None:
        self._camera = camera
        self._reader = reader
        self._state_lock = threading.Lock()
        self._state = "idle"
        self._stop_event = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._errors: "queue.Queue[Exception]" = queue.Queue()

    @property
    def state(self) -> str:
        with self._state_lock:
            return self._state

    def start(self, duration: int) -> None:
        with self._state_lock:
            if self._state not in ("idle", "error"):
                raise RuntimeError("Manager already running.")
            self._state = "starting"

        try:
            self._camera.start()
            self._reader.start()
        except Exception as exc:  # noqa: BLE001
            self._errors.put(exc)
            self._set_state("error")
            self.stop()
            raise

        self._stop_event.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            args=(duration,),
            name="MultimodalMonitor",
            daemon=True,
        )
        self._monitor_thread.start()
        self._set_state("running")

    def stop(self) -> None:
        self._stop_event.set()
        self._stop_components()
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=5)
        self._set_state("idle")

    def _monitor_loop(self, duration: int) -> None:
        try:
            if duration > 0:
                finished = self._stop_event.wait(timeout=duration)
                if not finished:
                    self._stop_components()
            else:
                self._stop_event.wait()
        except Exception as exc:  # noqa: BLE001
            self._errors.put(exc)
            self._stop_components()
            self._set_state("error")
        finally:
            self._set_state("idle")

    def _stop_components(self) -> None:
        for component in (self._camera, self._reader):
            try:
                component.stop()
            except Exception as exc:  # noqa: BLE001
                self._errors.put(exc)

    def _set_state(self, state: str) -> None:
        with self._state_lock:
            self._state = state

    def next_error(self) -> Optional[Exception]:
        try:
            return self._errors.get_nowait()
        except queue.Empty:
            return None


