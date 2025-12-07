# PowerShell script to run the GUI with proper PYTHONPATH
$env:PYTHONPATH = "$PSScriptRoot\src"
python src/gui/main.py

