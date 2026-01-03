from __future__ import annotations

import faulthandler
import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPixmap, QTextCharFormat
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from collectors.camera_collector import CameraCollector, CameraCollectorConfig
from collectors.multimodal_manager import MultimodalManager
from collectors.reader_collector import ReaderCollector, ReaderCollectorConfig


class LogSignal(QObject):
    """Thread-safe signal for logging messages from worker threads to GUI thread."""
    log_message = Signal(str, str)  # message, component


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Multimodal Data Collector")
        self._manager: Optional[MultimodalManager] = None
        self._camera_collector: Optional[CameraCollector] = None
        self._reader_collector: Optional[ReaderCollector] = None
        self._last_manager_state: str = "idle"

        # Create thread-safe log signal and connect to GUI update slot
        self._log_signal = LogSignal()
        self._log_signal.log_message.connect(self._append_log)

        self._preview_timer = QTimer(self)
        self._preview_timer.timeout.connect(self._refresh_preview)

        self._error_timer = QTimer(self)
        self._error_timer.timeout.connect(self._poll_errors)
        self._error_timer.start(500)

        self._state_timer = QTimer(self)
        self._state_timer.timeout.connect(self._poll_state)
        self._state_timer.start(500)

        self._setup_ui()
        self._load_cached_config()

    def _setup_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout()

        form_layout = QFormLayout()

        self.duration_input = QSpinBox()
        self.duration_input.setRange(1, 3600)
        self.duration_input.setValue(60)
        form_layout.addRow("Duration (sec)", self.duration_input)

        self.tag_population_input = QSpinBox()
        self.tag_population_input.setRange(1, 2000)
        self.tag_population_input.setValue(64)
        form_layout.addRow("Tag Population", self.tag_population_input)

        self.camera_config_input = QLineEdit()
        camera_btn = QPushButton("Browse")
        camera_btn.clicked.connect(lambda: self._select_file(self.camera_config_input))
        camera_row = self._build_browse_row(self.camera_config_input, camera_btn)
        form_layout.addRow("Camera config", camera_row)

        self.reader_config_input = QLineEdit()
        reader_btn = QPushButton("Browse")
        reader_btn.clicked.connect(lambda: self._select_file(self.reader_config_input))
        reader_row = self._build_browse_row(self.reader_config_input, reader_btn)
        form_layout.addRow("Reader config", reader_row)

        self.output_dir_input = QLineEdit()
        output_btn = QPushButton("Browse")
        output_btn.clicked.connect(lambda: self._select_directory(self.output_dir_input))
        output_row = self._build_browse_row(self.output_dir_input, output_btn)
        form_layout.addRow("Output directory", output_row)

        layout.addLayout(form_layout)

        button_row = QHBoxLayout()
        self.start_button = QPushButton("Start")
        self.start_button.clicked.connect(self._start_collection)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._stop_collection)
        button_row.addWidget(self.start_button)
        button_row.addWidget(self.stop_button)

        layout.addLayout(button_row)

        self.status_label = QLabel("Idle")
        layout.addWidget(self.status_label)

        # Create splitter for preview and log panel
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.preview_label = QLabel("Camera preview")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFixedHeight(320)
        splitter.addWidget(self.preview_label)

        # Logging panel
        self.log_panel = QPlainTextEdit()
        self.log_panel.setReadOnly(True)
        self.log_panel.setMaximumBlockCount(1000)  # Limit to last 1000 lines
        self.log_panel.setMinimumHeight(250)  # Set minimum height for log panel
        splitter.addWidget(self.log_panel)

        splitter.setStretchFactor(0, 1)  # Preview panel
        splitter.setStretchFactor(1, 1)  # Log panel - equal space with preview
        layout.addWidget(splitter)

        central.setLayout(layout)
        self.setCentralWidget(central)

    @staticmethod
    def _get_config_cache_path() -> Path:
        """Get the path to the configuration cache file."""
        # Use project directory for simplicity, can be changed to user directory
        project_root = Path(__file__).parent.parent.parent
        cache_file = project_root / ".datacltgui_config.json"
        return cache_file

    def _build_browse_row(self, line_edit: QLineEdit, button: QPushButton) -> QWidget:
        container = QWidget()
        row_layout = QHBoxLayout()
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.addWidget(line_edit)
        row_layout.addWidget(button)
        container.setLayout(row_layout)
        return container

    def _select_file(self, target: QLineEdit) -> None:
        file_path, _ = QFileDialog.getOpenFileName(self, "Select file")
        if file_path:
            target.setText(file_path)

    def _select_directory(self, target: QLineEdit) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select directory")
        if directory:
            target.setText(directory)

    def _start_collection(self) -> None:
        try:
            camera_config = self._load_camera_config()
            reader_config_path = Path(self.reader_config_input.text()).expanduser()
            if not reader_config_path.exists():
                raise FileNotFoundError("Reader config path is invalid.")
            output_dir = Path(self.output_dir_input.text()).expanduser()
            if not output_dir.exists():
                output_dir.mkdir(parents=True, exist_ok=True)
            session_dir = output_dir / datetime.now().strftime("%Y%m%d_%H%M%S")
            session_dir.mkdir(parents=True, exist_ok=True)

            camera_config.image_save_path = session_dir / "camera_frames"
            camera_config.csv_save_path = session_dir / "camera.csv"

            reader_save_path = session_dir / "rfid.csv"
            server_executable = self._resolve_reader_server_executable()

            reader_config = ReaderCollectorConfig(
                config_path=reader_config_path,
                save_path=reader_save_path,
                tag_population=self.tag_population_input.value(),
                duration=self.duration_input.value(),
                server_executable=server_executable,
            )

            # Create log callbacks for collectors (thread-safe)
            def camera_log_sink(msg: str) -> None:
                # Output to stdout for debugging
                print(f"[CameraCollector] {msg}")
                # Send to GUI via signal (thread-safe)
                self._log_signal.log_message.emit(msg, "CameraCollector")

            def reader_log_sink(msg: str) -> None:
                # Output to stdout for debugging
                print(f"[ReaderCollector] {msg}")
                # Send to GUI via signal (thread-safe)
                self._log_signal.log_message.emit(msg, "ReaderCollector")

            self._camera_collector = CameraCollector(camera_config, log_sink=camera_log_sink)
            self._reader_collector = ReaderCollector(reader_config, log_sink=reader_log_sink)
            self._manager = MultimodalManager(self._camera_collector, self._reader_collector)
            self._last_manager_state = "idle"  # Reset state tracking
            self._manager.start(duration=self.duration_input.value())

            self.start_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            self.status_label.setText(f"Running (session: {session_dir.name})")
            self._preview_timer.start(200)
            self._append_log(f"Collection started (session: {session_dir.name})", "GUI")
            # Save current configuration to cache
            self._save_config_to_cache()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Error", str(exc))

    def _stop_collection(self) -> None:
        """Stop collection manually - immediately update UI, cleanup happens in _handle_collection_finished."""
        if not self._manager:
            return

        # Immediately update UI to show stopping state
        self.stop_button.setEnabled(False)
        self.status_label.setText("Stopping...")
        self._append_log("Stopping collection...", "GUI")

        # Trigger stop (actual cleanup will happen when state changes to idle)
        self._manager.stop()

    def _refresh_preview(self) -> None:
        if not self._camera_collector:
            return
        frame = self._camera_collector.get_latest_frame()
        if frame is None:
            return
        image = self._convert_frame_to_qimage(frame)
        pixmap = QPixmap.fromImage(image).scaled(
            self.preview_label.width(),
            self.preview_label.height(),
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        self.preview_label.setPixmap(pixmap)

    def _poll_errors(self) -> None:
        if not self._manager:
            return
        error = self._manager.next_error()
        if error:
            QMessageBox.critical(self, "Collector error", str(error))
            self._stop_collection()

    def _poll_state(self) -> None:
        """Poll manager state and handle state transitions."""
        if not self._manager:
            return

        current_state = self._manager.state
        if current_state != self._last_manager_state:
            # State changed
            if self._last_manager_state == "running" and current_state == "idle":
                # Collection finished (either manually stopped or duration expired)
                self._handle_collection_finished()
            self._last_manager_state = current_state

    def _handle_collection_finished(self) -> None:
        """Handle collection finished (manual stop or duration expired)."""
        self._append_log("Collection finished.", "GUI")

        # Clean up resources
        self._preview_timer.stop()
        self._camera_collector = None
        self._reader_collector = None
        self._manager = None
        self._last_manager_state = "idle"  # Reset state tracking

        # Update UI
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.status_label.setText("Idle")
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.setText("Camera preview")

    def _append_log(self, message: str, component: str = "") -> None:
        """Append a log message to the log panel with appropriate color."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        timestamped_message = f"[{timestamp}] {message}"

        # Determine color based on component and message content
        color = self._determine_log_color(message, component)

        # Create text format with color
        text_format = QTextCharFormat()
        text_format.setForeground(QColor(color))

        # Append text with formatting
        cursor = self.log_panel.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.setCharFormat(text_format)
        cursor.insertText(timestamped_message + "\n")

        # Auto-scroll to bottom
        self.log_panel.ensureCursorVisible()

    def _determine_log_color(self, message: str, component: str) -> str:
        """Determine the log color based on component and message content."""
        msg_lower = message.lower()
        component_lower = component.lower()

        # Check for error keywords
        if any(keyword in msg_lower for keyword in ["error", "failed", "exception", "fatal"]):
            return "#FF0000"  # Red for errors

        # Check for warning keywords
        if any(keyword in msg_lower for keyword in ["warn", "warning"]):
            return "#FFA500"  # Orange/Yellow for warnings

        # Check for debug keywords
        if any(keyword in msg_lower for keyword in ["debug"]):
            return "#000000"  # Black for debug

        # Check component
        if "camera" in component_lower or "[cameracollector]" in msg_lower:
            return "#0000FF"  # Blue for camera

        if "rfid" in component_lower or "reader" in component_lower or "[readercollector]" in msg_lower or "[readerserver]" in msg_lower:
            return "#008000"  # Green for RFID/Reader

        # Default color (black)
        return "#000000"

    @staticmethod
    def _convert_frame_to_qimage(frame: np.ndarray) -> QImage:
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        height, width, channels = rgb_frame.shape
        bytes_per_line = channels * width
        return QImage(
            rgb_frame.data,
            width,
            height,
            bytes_per_line,
            QImage.Format.Format_RGB888,
        )

    def _load_camera_config(self) -> CameraCollectorConfig:
        path = Path(self.camera_config_input.text()).expanduser()
        if not path.exists():
            raise FileNotFoundError("Camera config path is invalid.")
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)

        required = ["camera_id", "width", "height", "fps"]
        for field in required:
            if field not in data:
                raise ValueError(f"Camera config missing '{field}'.")

        return CameraCollectorConfig(
            camera_id=int(data["camera_id"]),
            width=int(data["width"]),
            height=int(data["height"]),
            fps=int(data["fps"]),
            image_save_path=Path("."),
            csv_save_path=Path("camera.csv"),
            duration=self.duration_input.value(),
        )

    @staticmethod
    def _resolve_reader_server_executable() -> Path:
        candidate = Path("src\\rfid\\ReaderServer\\ReaderServer\\bin\\Release\\net8.0\\ReaderServer.exe")
        if not candidate.exists():
            raise FileNotFoundError(
                f"ReaderServer executable not found at {candidate}. Build the project first."
            )
        return candidate

    def _load_cached_config(self) -> None:
        """Load cached configuration from file if it exists."""
        cache_path = self._get_config_cache_path()
        if not cache_path.exists():
            return

        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                config = json.load(f)

            # Load duration
            if "duration" in config and isinstance(config["duration"], int):
                if 1 <= config["duration"] <= 3600:
                    self.duration_input.setValue(config["duration"])

            # Load tag population
            if "tag_population" in config and isinstance(config["tag_population"], int):
                if 1 <= config["tag_population"] <= 2000:
                    self.tag_population_input.setValue(config["tag_population"])

            # Load camera config path (validate if file exists)
            if "camera_config" in config and isinstance(config["camera_config"], str):
                camera_path = Path(config["camera_config"]).expanduser()
                if camera_path.exists():
                    self.camera_config_input.setText(str(camera_path))
                elif config["camera_config"]:  # Keep the path even if it doesn't exist
                    self.camera_config_input.setText(config["camera_config"])

            # Load reader config path (validate if file exists)
            if "reader_config" in config and isinstance(config["reader_config"], str):
                reader_path = Path(config["reader_config"]).expanduser()
                if reader_path.exists():
                    self.reader_config_input.setText(str(reader_path))
                elif config["reader_config"]:  # Keep the path even if it doesn't exist
                    self.reader_config_input.setText(config["reader_config"])

            # Load output directory (validate if directory exists)
            if "output_dir" in config and isinstance(config["output_dir"], str):
                output_path = Path(config["output_dir"]).expanduser()
                if output_path.exists() and output_path.is_dir():
                    self.output_dir_input.setText(str(output_path))
                elif config["output_dir"]:  # Keep the path even if it doesn't exist
                    self.output_dir_input.setText(config["output_dir"])

        except (json.JSONDecodeError, IOError, KeyError) as exc:
            # If cache file is corrupted, log and continue with defaults
            # Log panel should be ready at this point, but handle gracefully if not
            try:
                self._append_log(f"WARNING: Failed to load cached config: {exc}", "GUI")
            except Exception:  # noqa: BLE001
                # If log panel is not ready, silently continue
                pass

    def _save_config_to_cache(self) -> None:
        """Save current configuration to cache file."""
        try:
            # Convert relative paths to absolute paths for better portability
            camera_config_text = self.camera_config_input.text()
            reader_config_text = self.reader_config_input.text()
            output_dir_text = self.output_dir_input.text()

            # Convert to absolute paths if they're not empty
            camera_config_path = (
                str(Path(camera_config_text).expanduser().resolve())
                if camera_config_text
                else ""
            )
            reader_config_path = (
                str(Path(reader_config_text).expanduser().resolve())
                if reader_config_text
                else ""
            )
            output_dir_path = (
                str(Path(output_dir_text).expanduser().resolve())
                if output_dir_text
                else ""
            )

            config = {
                "duration": self.duration_input.value(),
                "tag_population": self.tag_population_input.value(),
                "camera_config": camera_config_path,
                "reader_config": reader_config_path,
                "output_dir": output_dir_path,
            }

            cache_path = self._get_config_cache_path()
            cache_path.parent.mkdir(parents=True, exist_ok=True)

            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=2, ensure_ascii=False)

        except (IOError, OSError) as exc:
            # If we can't save the cache, it's not critical - just log it
            self._append_log(f"WARNING: Failed to save config cache: {exc}", "GUI")

    def closeEvent(self, event) -> None:
        """Override closeEvent to save configuration before closing."""
        self._save_config_to_cache()
        super().closeEvent(event)


# Global variable to store the main window instance for exception handler
_main_window_instance: Optional[MainWindow] = None


def _global_excepthook(exc_type, exc_value, exc_traceback):
    """Global exception handler to log unhandled exceptions with full stack trace."""
    if exc_type is KeyboardInterrupt:
        # Allow normal keyboard interrupt handling
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    # Format exception information
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    exception_name = exc_type.__name__
    exception_message = str(exc_value)
    
    # Get full traceback as string
    traceback_lines = traceback.format_exception(exc_type, exc_value, exc_traceback)
    traceback_text = "".join(traceback_lines)
    
    # Format error message
    error_message = (
        f"Unhandled exception at {timestamp}\n"
        f"Exception type: {exception_name}\n"
        f"Exception message: {exception_message}\n"
        f"\nFull traceback:\n{traceback_text}"
    )
    
    # Output to stderr (console)
    print(error_message, file=sys.stderr)
    
    # Also try to log to GUI if available
    global _main_window_instance
    if _main_window_instance is not None:
        try:
            # Use signal to ensure thread safety
            _main_window_instance._log_signal.log_message.emit(
                f"FATAL: Unhandled exception: {exception_name}: {exception_message}\n"
                f"See stderr for full traceback.",
                "GUI"
            )
            # Also log the full traceback as a separate message
            _main_window_instance._log_signal.log_message.emit(
                f"Traceback:\n{traceback_text}",
                "GUI"
            )
        except Exception:  # noqa: BLE001
            # If GUI logging fails, just continue
            pass


def main() -> None:
    global _main_window_instance
    
    # Optional: Enable faulthandler for crash debugging
    # Set environment variable ENABLE_FAULTHANDLER=1 to enable
    if os.getenv("ENABLE_FAULTHANDLER", "").lower() in ("1", "true", "yes"):
        log_file = Path("faulthandler.log")
        try:
            faulthandler.enable(file=open(log_file, "w", encoding="utf-8"))
            print(f"Faulthandler enabled. Crash logs will be written to: {log_file}")
        except Exception as exc:  # noqa: BLE001
            print(f"Warning: Failed to enable faulthandler: {exc}", file=sys.stderr)
    
    # Set global exception handler
    sys.excepthook = _global_excepthook
    
    app = QApplication(sys.argv)
    window = MainWindow()
    _main_window_instance = window
    window.resize(800, 600)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
