# Build the portable Windows application on Windows; Python is bundled in the exe.
param([string]$Python = "")
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Python) { $Python = (Get-Command python -ErrorAction Stop).Source }
$venv = Join-Path $env:TEMP ('agy-build-' + [guid]::NewGuid().ToString('N'))
try {
    & $Python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create build environment' }
    $builder = Join-Path $venv 'Scripts/python.exe'
    & $builder -c 'import tkinter'
    if ($LASTEXITCODE -ne 0) { throw 'Python must include Tk' }
    & $builder -m pip install --disable-pip-version-check --quiet 'pyinstaller==6.22.3'
    if ($LASTEXITCODE -ne 0) { throw 'Could not install PyInstaller' }
    & $builder -m PyInstaller --noconfirm --clean --onefile --windowed `
        --name Antigravity-Patcher --icon (Join-Path $root 'assets/icon.ico') `
        --distpath (Join-Path $root 'dist') --workpath (Join-Path $venv 'work') `
        --specpath (Join-Path $venv 'spec') --paths $root `
        --exclude-module rich --exclude-module questionary --exclude-module prompt_toolkit `
        (Join-Path $root 'agy_gui.py')
    if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
    Write-Host "Built: $(Join-Path $root 'dist/Antigravity-Patcher.exe')"
} finally {
    if (Test-Path $venv) { Remove-Item -LiteralPath $venv -Recurse -Force }
}
