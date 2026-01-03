# PowerShell script to run the GUI with proper PYTHONPATH
$env:PYTHONPATH = "$PSScriptRoot\src"
conda activate mtrack_collect
python src/gui/main.py