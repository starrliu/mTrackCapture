from __future__ import annotations

import csv
import queue
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

STATUS_PREFIX = "#"
DATA_HEADER = [
    "TimeStamp",
    "EpcId",
    "RSSI",
    "Phase",
    "ReadCnt",
    "AntennaID",
    "Frequency",
    "DopplerFrequency",
]


LogSink = Callable[[str], None]


@dataclass
class ReaderCollectorConfig:
    config_path: Path
    save_path: Path
    tag_population: int
    duration: int
    server_executable: Path
    host: str = "127.0.0.1"
    port: int = 9100


class ReaderCollector:
    """
    Spawns the C# ReaderServer, controls it through TCP, and persists tag data.
    """
    
    # Set to True to enable debug output
    _enable_debug = False

    def __init__(
        self,
        config: ReaderCollectorConfig,
        log_sink: Optional[LogSink] = None,
    ) -> None:
        self._config = config
        self._log = log_sink or (lambda msg: print(f"[ReaderCollector] {msg}"))
        self._status_queue: queue.Queue[str] = queue.Queue()
        self._process: Optional[subprocess.Popen[str]] = None
        self._socket: Optional[socket.socket] = None
        self._reader_file = None
        self._writer_file = None
        self._reader_thread: Optional[threading.Thread] = None
        self._csv_file = None
        self._csv_writer: Optional[csv.writer] = None
        self._stop_event = threading.Event()
        self._current_state = "idle"

    @property
    def state(self) -> str:
        return self._current_state

    @staticmethod
    def _strip_bom(text: str) -> str:
        """Remove UTF-8 BOM (Byte Order Mark) if present."""
        if text.startswith('\ufeff'):
            return text[1:]
        return text
    
    def _debug_log(self, msg: str) -> None:
        """Log debug message if debug is enabled."""
        if self._enable_debug:
            self._log(msg)

    def start(self, timeout: float = 30.0) -> None:
        if self._current_state != "idle":
            raise RuntimeError("ReaderCollector can only start from idle state.")

        self._log("Starting ReaderServer subprocess...")
        self._launch_reader_server()
        self._log("Connecting to ReaderServer socket...")
        self._connect_to_server(timeout=timeout)
        
        self._log("Waiting for ReaderServer readiness...")
        # Read #READY message before starting stream thread to avoid missing it
        self._read_initial_status(timeout=timeout)
        
        self._start_stream_thread()

        self._log("Sending START command...")
        self._send_command("START")
        self._wait_for_status("#STARTED", timeout=timeout)
        self._current_state = "running"
        self._log("ReaderCollector is running.")

    def stop(self, timeout: float = 5.0) -> None:
        if self._current_state == "idle":
            return

        self._log("Stopping ReaderCollector...")
        
        # Step 1: Set stop event first to signal stream thread to exit
        self._stop_event.set()
        
        # Step 2: Shorten socket timeout to make readline() return faster
        if self._socket:
            try:
                self._socket.settimeout(0.5)  # Very short timeout for fast response
            except Exception:  # noqa: BLE001
                pass
        
        # Step 3: Try to send STOP command gracefully (may fail if socket is already closed)
        stop_ack_timeout = min(2.0, timeout * 0.3)  # Short timeout for STOPPED (30% of total)
        try:
            if self._writer_file:
                self._send_command("STOP")
                self._wait_for_status("#STOPPED", timeout=stop_ack_timeout)
        except Exception as exc:  # noqa: BLE001
            # It's OK if we can't send STOP or get acknowledgement
            self._log(f"Note: Could not send STOP command or get acknowledgement: {exc}")

        # Step 4: Close socket and reader file to interrupt any blocking readline() call
        # This will cause readline() to fail immediately
        if self._reader_file:
            try:
                self._reader_file.close()
            except Exception:  # noqa: BLE001
                pass
        
        if self._socket:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)  # Shutdown before close for immediate effect
            except Exception:  # noqa: BLE001
                pass
            try:
                self._socket.close()
            except Exception:  # noqa: BLE001
                pass
        
        # Step 5: Wait for reader thread to exit with remaining timeout
        thread_join_timeout = max(1.0, timeout - stop_ack_timeout)
        if self._reader_thread:
            self._reader_thread.join(timeout=thread_join_timeout)
            if self._reader_thread.is_alive():
                self._log("WARNING: Reader thread did not exit within timeout")

        # Step 6: Cleanup remaining resources
        self._cleanup()
        self._current_state = "idle"
        self._log("ReaderCollector stopped.")

    def _launch_reader_server(self) -> None:
        args = [
            str(self._config.server_executable),
            "--config",
            str(self._config.config_path),
            "--tag-population",
            str(self._config.tag_population),
            "--port",
            str(self._config.port),
        ]

        self._process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        threading.Thread(
            target=self._drain_process_output,
            name="ReaderServerLog",
            daemon=True,
        ).start()

    def _connect_to_server(self, timeout: float) -> None:
        deadline = time.time() + timeout
        last_error: Optional[Exception] = None
        while time.time() < deadline:
            try:
                sock = socket.create_connection(
                    (self._config.host, self._config.port), timeout=2
                )
                # Set socket timeout to avoid blocking indefinitely on readline()
                sock.settimeout(30.0)
                self._socket = sock
                self._reader_file = sock.makefile("r", encoding="utf-8", newline="\n")
                self._writer_file = sock.makefile("w", encoding="utf-8", newline="\n")
                self._config.save_path.parent.mkdir(parents=True, exist_ok=True)
                self._csv_file = open(self._config.save_path, "w", newline="", encoding="utf-8")
                self._csv_writer = csv.writer(self._csv_file)
                self._csv_writer.writerow(DATA_HEADER)
                self._csv_file.flush()
                return
            except OSError as err:
                last_error = err
                time.sleep(0.25)

        raise TimeoutError(f"Unable to connect to ReaderServer: {last_error}")

    def _start_stream_thread(self) -> None:
        if not self._reader_file or not self._csv_writer:
            raise RuntimeError("Connection not initialized before starting stream thread.")

        self._reader_thread = threading.Thread(
            target=self._consume_stream,
            name="ReaderCollectorStream",
            daemon=True,
        )
        self._reader_thread.start()

    def _read_initial_status(self, timeout: float) -> None:
        """Read the initial #READY message before starting the stream thread."""
        if not self._reader_file:
            raise RuntimeError("Reader file not initialized.")
        
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                # Use a short timeout for the initial read
                if self._socket:
                    self._socket.settimeout(2.0)
                line = self._reader_file.readline()
                if not line:
                    time.sleep(0.1)
                    continue
                payload = self._strip_bom(line.strip())
                if payload.startswith(STATUS_PREFIX):
                    self._status_queue.put(payload)
                    if payload == "#READY":
                        # 重置 socket 超时为正常值（用于后续数据流读取）
                        if self._socket:
                            self._socket.settimeout(30.0)
                        return
                else:
                    # Unexpected data, put it back in queue or log
                    self._log(f"Unexpected initial message: {repr(payload)}")
            except socket.timeout:
                # Continue waiting
                continue
            except Exception as exc:  # noqa: BLE001
                self._log(f"Error reading initial status: {exc}")
                time.sleep(0.1)
        
        raise TimeoutError("Timeout waiting for #READY message")

    def _consume_stream(self) -> None:
        assert self._reader_file is not None
        assert self._socket is not None
        
        self._debug_log("DEBUG: Stream consumption thread started")
        consecutive_timeouts = 0
        max_consecutive_timeouts = 100  # 允许连续超时（正常情况：没有标签时）
        
        while not self._stop_event.is_set():
            try:
                # Check stop event before blocking read
                if self._stop_event.is_set():
                    break
                    
                line = self._reader_file.readline()
                
                # Check stop event again after read
                if self._stop_event.is_set():
                    break
                
                consecutive_timeouts = 0  # 重置超时计数器
                
                if not line:
                    # Connection closed
                    self._debug_log("DEBUG: Stream closed (readline returned empty)")
                    break
                payload = self._strip_bom(line.strip())
                if not payload:
                    continue
                if payload.startswith(STATUS_PREFIX):
                    self._debug_log(f"DEBUG: Received status message: {payload}")
                    self._status_queue.put(payload)
                else:
                    self._debug_log(f"DEBUG: Received data row (length: {len(payload)}): {payload[:50]}...")
                    self._write_data_row(payload)
            except socket.timeout:
                # Check if we should stop before continuing
                if self._stop_event.is_set():
                    break
                # Timeout is expected when no tags are detected (normal behavior)
                consecutive_timeouts += 1
                if consecutive_timeouts >= max_consecutive_timeouts:
                    # 如果连续超时次数过多，可能是连接问题
                    self._log(f"Too many consecutive timeouts ({consecutive_timeouts}), connection may be dead")
                    break
                # 正常情况：没有标签时超时，静默继续
                continue
            except (BrokenPipeError, ConnectionError) as exc:
                # 连接已断开（这些异常必须在 OSError 之前捕获）
                if self._stop_event.is_set():
                    # Socket was closed intentionally during stop, exit immediately
                    break
                self._log(f"Connection broken: {exc}")
                break
            except (OSError, ValueError) as exc:
                # Check if stop was requested first
                if self._stop_event.is_set():
                    # Socket was closed during stop, exit immediately
                    break
                
                # 处理 socket 超时后的读取错误
                error_msg = str(exc).lower()
                if "timed out" in error_msg or "cannot read from timed out object" in error_msg:
                    # 这是正常的超时情况（没有标签时），继续等待
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= max_consecutive_timeouts:
                        self._log(f"Too many consecutive timeout errors ({consecutive_timeouts})")
                        break
                    # 尝试重置 socket 超时，然后继续（但只在未停止时）
                    if not self._stop_event.is_set():
                        try:
                            if self._socket:
                                self._socket.settimeout(30.0)
                        except Exception:  # noqa: BLE001
                            pass
                    continue
                else:
                    # 其他 OSError/ValueError，可能是真正的连接错误
                    self._log(f"Connection error in stream consumption: {exc}")
                    if self._stop_event.is_set():
                        break
                    # 检查连接是否真的断开
                    try:
                        if self._socket and self._socket.fileno() == -1:
                            self._log("Socket file descriptor invalid, connection closed")
                            break
                    except Exception:  # noqa: BLE001
                        break
                    time.sleep(0.1)
            except Exception as exc:  # noqa: BLE001
                self._log(f"Error in stream consumption: {exc}")
                if self._stop_event.is_set():
                    break
                # 继续尝试读取，但检查连接状态
                try:
                    if self._socket and self._socket.fileno() == -1:
                        self._log("Socket is closed, exiting stream consumption")
                        break
                except Exception:  # noqa: BLE001
                    break
                time.sleep(0.1)

    def _write_data_row(self, payload: str) -> None:
        self._debug_log(f"DEBUG: _write_data_row called with payload: {payload[:50]}...")
        if self._csv_writer is None:
            self._debug_log("DEBUG: _write_data_row: csv_writer is None, returning")
            return
        parts = payload.split(",")
        self._debug_log(f"DEBUG: Split into {len(parts)} parts, expected {len(DATA_HEADER)}")
        if len(parts) != len(DATA_HEADER):
            self._log(f"Skipping malformed row: {payload} (got {len(parts)} parts, expected {len(DATA_HEADER)})")
            return
        self._csv_writer.writerow(parts)
        self._debug_log("DEBUG: Row written to CSV")
        if self._csv_file:
            self._csv_file.flush()
            self._debug_log("DEBUG: CSV file flushed")

    def _wait_for_status(self, expected: str, timeout: float) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = max(0.0, deadline - time.time())
            try:
                msg = self._status_queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"Timeout waiting for status {expected}") from exc

            # Strip BOM in case it wasn't removed earlier (defensive)
            msg = self._strip_bom(msg)
            if msg == expected:
                return
            if msg.startswith("#ERROR"):
                raise RuntimeError(f"ReaderServer reported error: {msg}")
            self._log(f"Ignoring status: {msg}")

        raise TimeoutError(f"Timeout waiting for status {expected}")

    def _send_command(self, command: str) -> None:
        if not self._writer_file:
            raise RuntimeError("Writer stream is not available.")
        self._writer_file.write(f"{command}\n")
        self._writer_file.flush()

    def _cleanup(self) -> None:
        if self._reader_file:
            self._reader_file.close()
        if self._writer_file:
            self._writer_file.close()
        if self._socket:
            self._socket.close()
        if self._csv_file:
            self._csv_file.close()
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()

        self._reader_file = None
        self._writer_file = None
        self._socket = None
        self._csv_file = None
        self._csv_writer = None
        self._process = None
        self._stop_event.clear()

    def _drain_process_output(self) -> None:
        if not self._process or not self._process.stdout:
            return
        for line in self._process.stdout:
            self._log(f"[ReaderServer] {line.rstrip()}")

    def __del__(self) -> None:
        try:
            self.stop()
        except Exception:
            pass


