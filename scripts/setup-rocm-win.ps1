# Set up an isolated Python 3.12 .venv in this repo with AMD's official Windows ROCm 7.2.1 PyTorch wheels.
# Supported hardware: Windows 11 with RX 7000 / RX 9000 / Radeon PRO W7000 / Ryzen AI 300+ & matching Adrenalin driver.
param([switch]$WithWhisper)
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DesktopTools = Join-Path $env:LOCALAPPDATA "Programs\KTVibes\tools"

$uv = (Get-Command uv -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
if (-not $uv) { $uv = Join-Path $DesktopTools "uv\uv.exe" }
if (-not (Test-Path $uv)) { throw "uv not found on PATH or in $DesktopTools\uv." }

$py312 = Get-ChildItem (Join-Path $DesktopTools "python") -Filter "python.exe" -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.Directory.Name -match '^cpython-3\.12\.' } | Select-Object -First 1 -ExpandProperty FullName
$pyArg = if ($py312) { $py312 } else { "3.12" }

Push-Location $RepoRoot
try {
    & $uv venv .venv --python $pyArg
    if ($LASTEXITCODE -ne 0) { throw "uv venv failed" }

    $VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    $base = "https://repo.radeon.com/rocm/windows/rocm-rel-7.2.1"

    # uv rejects '+' in amdclang++ console_script inside rocm_sdk_core, so install that wheel via pip.
    & $uv pip install --python $VenvPy pip
    & $VenvPy -m pip install --no-deps "$base/rocm_sdk_core-7.2.1-py3-none-win_amd64.whl"
    if ($LASTEXITCODE -ne 0) { throw "rocm_sdk_core install failed" }

    & $uv pip install --python $VenvPy `
        "$base/rocm_sdk_devel-7.2.1-py3-none-win_amd64.whl" `
        "$base/rocm_sdk_libraries_custom-7.2.1-py3-none-win_amd64.whl" `
        "$base/rocm-7.2.1.tar.gz" `
        "$base/torch-2.9.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl" `
        "$base/torchaudio-2.9.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl"
    if ($LASTEXITCODE -ne 0) { throw "ROCm PyTorch install failed" }

    # Sync amdhip64_7.dll with Windows System32 if the installed Adrenalin driver ships a newer version.
    $sysHip = Join-Path $env:SystemRoot "System32\amdhip64_7.dll"
    $venvHip = Join-Path $RepoRoot ".venv\Lib\site-packages\_rocm_sdk_core\bin\amdhip64_7.dll"
    if ((Test-Path $sysHip) -and (Test-Path $venvHip)) {
        $sysVer = [version](Get-Item $sysHip).VersionInfo.FileVersion
        $venvVer = [version](Get-Item $venvHip).VersionInfo.FileVersion
        if ($sysVer -gt $venvVer) {
            Write-Host "Updating venv amdhip64_7.dll ($venvVer -> $sysVer) from System32 to match AMD driver..."
            Copy-Item $sysHip $venvHip -Force
        }
    }

    # Install KTVibes and its non-PyTorch dependencies.
    & $uv pip install --python $VenvPy --no-deps demucs==4.0.1
    & $uv pip install --python $VenvPy `
        "setuptools<81" `
        fastapi "uvicorn[standard]" "yt-dlp[default]" httpx qrcode soundfile `
        "pypinyin>=0.55.0" "g2pk2>=0.0.3" "python-mecab-ko>=1.3.7" "cmudict>=1.1.3" `
        "certifi>=2026.7.22" "pykakasi>=2.3.0" "tojyutping>=3.2.0" `
        dora-search einops "julius>=0.2.3" "lameenc>=1.2" openunmix pyyaml tqdm `
        pytest pytest-asyncio
    & $uv pip install --python $VenvPy --no-deps -e .
    if ($LASTEXITCODE -ne 0) { throw "KTVibes dependency install failed" }

    if ($WithWhisper) {
        # Install Whisper alignment packages without letting PyPI torch overwrite ROCm torch.
        & $uv pip install --python $VenvPy --no-deps "stable-ts>=2.19" openai-whisper
        & $uv pip install --python $VenvPy tiktoken more-itertools numba regex
        if ($LASTEXITCODE -ne 0) { throw "Whisper optional dependency install failed" }
    }

    & $VenvPy -c "import ktvibes; from ktvibes import device; print('Ready! Selected:', device.describe(device.select()))"
}
finally {
    Pop-Location
}
