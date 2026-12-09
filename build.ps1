# Builds dist\Kiloframe.exe (one file, no console).
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) {
    uv venv --python 3.12 .venv
}
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
.venv\Scripts\python.exe tools\make_logo.py
.venv\Scripts\python.exe -m pytest -q tests
if ($LASTEXITCODE -ne 0) { throw "tests failed" }
$extra = @()
foreach ($f in @("update_pubkey.txt", "release.json")) {   # signed auto-update
    if (Test-Path "kiloframe\$f") { $extra += @("--add-data", "kiloframe\$f;kiloframe") }
}
.venv\Scripts\pyinstaller.exe --noconfirm --clean --onefile --windowed --name Kiloframe `
    --icon kiloframe\static\logo.ico --version-file version_info.txt `
    --add-data "kiloframe\static;kiloframe\static" `
    --add-data "kiloframe\renderers\blender_ctl.py;kiloframe\renderers" @extra `
    --collect-submodules webview --collect-submodules kiloframe `
    --hidden-import clr --hidden-import cryptography --hidden-import win32timezone `
    --hidden-import zstandard `
    run_kiloframe.py
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }
Write-Host "Built dist\Kiloframe.exe"
