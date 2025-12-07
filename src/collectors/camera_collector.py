from __future__ import annotations

import csv
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np


LogSink = Callable[[str], None]


@dataclass
class CameraCollectorConfig:
    camera_id: int
    width: int
    height: int
    fps: int
    image_save_path: Path
    csv_save_path: Path
    duration: int


class CameraCollector:
    """
    Capture frames from an OpenCV-compatible camera and persist metadata/images.
    """

    def __init__(self, config: CameraCollectorConfig, log_sink: Optional[LogSink] = None) -> None:
        self._config = config
        self._log = log_sink or (lambda msg: print(f"[CameraCollector] {msg}"))
        self._state = "idle"
        self._capture = None
        self._capture_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._latest_frame_lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._csv_file = None
        self._csv_writer = None
        self._frame_counter = 0

    @property
    def state(self) -> str:
        return self._state

    def start(self) -> None:
        if self._state != "idle":
            raise RuntimeError("CameraCollector can only start from idle state.")

        self._log("Starting CameraCollector...")
        self._ensure_paths()
        self._initialize_camera()
        self._initialize_csv()

        self._stop_event.clear()
        self._capture_thread = threading.Thread(
            target=self._capture_loop,
            name="CameraCollectorLoop",
            daemon=True,
        )
        self._capture_thread.start()
        self._state = "running"
        self._log("CameraCollector started.")

    def stop(self) -> None:
        if self._state == "idle":
            return
        self._log("Stopping CameraCollector...")
        self._stop_event.set()
        if self._capture_thread:
            self._capture_thread.join(timeout=5)

        self._release_resources()
        self._state = "idle"
        self._log("CameraCollector stopped.")

    def get_latest_frame(self) -> Optional[np.ndarray]:
        with self._latest_frame_lock:
            if self._latest_frame is None:
                return None
            return self._latest_frame.copy()

    def _ensure_paths(self) -> None:
        self._config.image_save_path.mkdir(parents=True, exist_ok=True)
        self._config.csv_save_path.parent.mkdir(parents=True, exist_ok=True)

    def _initialize_camera(self) -> None:
        self._capture = cv2.VideoCapture(self._config.camera_id, cv2.CAP_DSHOW)
        if not self._capture.isOpened():
            raise RuntimeError("Failed to open camera.")
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, self._config.width)
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self._config.height)
        self._capture.set(cv2.CAP_PROP_FPS, self._config.fps)
        self._capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter.fourcc('M', 'J', 'P', 'G'))

        self._frame_counter = 0

    def _initialize_csv(self) -> None:
        self._csv_file = open(self._config.csv_save_path, "w", newline="", encoding="utf-8")
        self._csv_writer = csv.writer(self._csv_file)
        self._csv_writer.writerow(["TimeStamp", "FrameID"])

    def _capture_loop(self) -> None:
        assert self._capture is not None
        assert self._csv_writer is not None
        start_time = time.time()
        
        # Performance statistics
        stats_interval = 30  # Print stats every N frames
        total_read_time = 0.0
        total_imwrite_time = 0.0
        total_csv_time = 0.0
        total_lock_time = 0.0
        total_loop_time = 0.0
        
        while not self._stop_event.is_set():
            loop_start = time.time()
            
            # Measure read time
            read_start = time.time()
            ret, frame = self._capture.read()
            read_time = time.time() - read_start
            total_read_time += read_time
            
            if not ret:
                self._log("ERROR: Failed to read frame, stopping capture.")
                break
            self._frame_counter += 1
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            filename = f"{self._frame_counter:08d}.jpg"
            file_path = self._config.image_save_path / filename
            
            # Measure imwrite time
            imwrite_start = time.time()
            cv2.imwrite(str(file_path), frame)
            imwrite_time = time.time() - imwrite_start
            total_imwrite_time += imwrite_time
            
            # Measure CSV write time
            csv_start = time.time()
            self._csv_writer.writerow([timestamp, self._frame_counter])
            self._csv_file.flush()
            csv_time = time.time() - csv_start
            total_csv_time += csv_time
            
            # Measure lock time
            lock_start = time.time()
            with self._latest_frame_lock:
                self._latest_frame = frame.copy()
            lock_time = time.time() - lock_start
            total_lock_time += lock_time
            
            loop_time = time.time() - loop_start
            total_loop_time += loop_time
            
            # Print statistics periodically
            if self._frame_counter % stats_interval == 0:
                avg_read = total_read_time / stats_interval
                avg_imwrite = total_imwrite_time / stats_interval
                avg_csv = total_csv_time / stats_interval
                avg_lock = total_lock_time / stats_interval
                avg_loop = total_loop_time / stats_interval
                fps = 1.0 / avg_loop if avg_loop > 0 else 0
                
                self._log(f"DEBUG: Frame {self._frame_counter} - "
                          f"FPS: {fps:.2f}, "
                          f"Loop: {avg_loop*1000:.2f}ms, "
                          f"Read: {avg_read*1000:.2f}ms, "
                          f"Imwrite: {avg_imwrite*1000:.2f}ms, "
                          f"CSV: {avg_csv*1000:.2f}ms, "
                          f"Lock: {avg_lock*1000:.2f}ms")
                
                # Reset counters
                total_read_time = 0.0
                total_imwrite_time = 0.0
                total_csv_time = 0.0
                total_lock_time = 0.0
                total_loop_time = 0.0

            if self._config.duration > 0 and (time.time() - start_time) >= self._config.duration:
                break

        self._stop_event.set()

    def _release_resources(self) -> None:
        if self._capture:
            self._capture.release()
        if self._csv_file:
            self._csv_file.close()
        self._capture = None
        self._csv_file = None
        self._csv_writer = None
        with self._latest_frame_lock:
            self._latest_frame = None

    def __del__(self) -> None:
        try:
            self.stop()
        except Exception:
            pass


