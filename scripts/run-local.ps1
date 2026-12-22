# Launch KTVibes directly from this git repo's .venv (no build step required).
# Keeps the repo's own ./cache isolated from any desktop installation in %LOCALAPPDATA%\Programs\KTVibes,
# while reusing bundled ffmpeg/node tools and pre-downloaded Torch models if present.
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "Repo .venv not found. Run .\scripts\setup-rocm-win.ps1 first."
}

$DesktopDir = Join-Path $env:LOCALAPPDATA "Programs\KTVibes"
$FfmpegBin = Join-Path $DesktopDir "tools\ffmpeg\bin"
$NodeDir = Join-Path $DesktopDir "tools\node"
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -and (Test-Path $FfmpegBin)) {
    $env:PATH = "$FfmpegBin;$env:PATH"
}
if (-not (Get-Command node -ErrorAction SilentlyContinue) -and (Test-Path $NodeDir)) {
    $env:PATH = "$NodeDir;$env:PATH"
}
$DesktopModels = Join-Path $DesktopDir "cache\models"
if (-not $env:TORCH_HOME -and (Test-Path $DesktopModels)) {
    $env:TORCH_HOME = $DesktopModels
}

Push-Location $RepoRoot
try {
    & $VenvPython -c "import ktvibes; from ktvibes import device; print('Compute device:', device.describe(device.select()), flush=True)"
    # Run python.exe directly (avoiding the ktvibes.exe shim wrapper so Ctrl+C reaches uvicorn cleanly).
    & $VenvPython -c "import sys; from ktvibes.main import run; sys.argv = ['ktvibes', *sys.argv[1:]]; run()" @args
}
finally {
    Pop-Location
}
