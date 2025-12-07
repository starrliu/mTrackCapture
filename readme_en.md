# Multimodal Data Collection

PySide6-based GUI plus supporting services to capture RFID (Impinj) and camera data in sync.

## Project layout

- `src/rfid/ReaderServer/` – C# OctaneSDK TCP server streaming tag records.
- `src/collectors/` – Python controllers for RFID, camera, and multimodal coordination.
- `src/gui/main.py` – GUI entry point with parameter inputs and live video preview.
- `legacy/` – Historic reference implementations (read-only).

## Prerequisites

- .NET 8 SDK (builds ReaderServer).
- Python 3.10+ with `pip`.
- Hardware dependencies: Impinj Speedway reader, USB/DirectShow-compatible camera.

Recommended Python packages:

```bash
pip install PySide6 opencv-python numpy
```

## Build ReaderServer

```bash
dotnet build src/rfid/ReaderServer/ReaderServer/ReaderServer.csproj -c Release
```

The GUI expects the executable at `src/rfid/ReaderServer/ReaderServer/bin/Debug/net8.0/ReaderServer.exe`
by default; adjust `MainWindow._resolve_reader_server_executable` if you prefer another location.

## Configuration files

### Reader (JSON)

```json
{
  "hostName": "speedwayr-10-25-32",
  "antennaPorts": [1, 2],
  "rfMode": 1002,
  "searchMode": 3,
  "session": 1,
  "epcLength": 96,
  "epcPrefix": "",
  "epcSuffix": ""
}
```

### Camera (JSON)

```json
{
  "camera_id": 0,
  "width": 1920,
  "height": 1080,
  "fps": 30
}
```

## Running the GUI

### Option 1: Using the PowerShell script (Windows)

```powershell
.\run_gui.ps1
```

### Option 2: Set PYTHONPATH environment variable

**PowerShell:**
```powershell
$env:PYTHONPATH = "$PWD\src"
python src/gui/main.py
```

**Command Prompt (cmd):**
```cmd
set PYTHONPATH=%CD%\src
python src\gui\main.py
```

**Linux/Mac (bash):**
```bash
export PYTHONPATH=$(pwd)/src
python src/gui/main.py
```

### Option 3: Run from src directory

```bash
cd src
python gui/main.py
```

1. Select reader/camera config files and an output directory.
2. Set `duration` and `tagPopulation`.
3. Click **Start** to launch both collectors; a session subfolder with `camera_frames/`, `camera.csv`, and `rfid.csv` is created automatically.
4. Use **Stop** to abort early; otherwise the manager stops automatically after the configured duration.

Errors (camera initialization, reader failures, TCP disconnects) surface through GUI message boxes. Collected frames are displayed live in the preview pane.
