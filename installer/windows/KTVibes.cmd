@echo off
setlocal
set "APP_DIR=%~dp0"
set "PATH=%APP_DIR%tools\ffmpeg\bin;%APP_DIR%tools\node;%APP_DIR%tools\uv;%PATH%"
set "UV_PYTHON_INSTALL_DIR=%APP_DIR%tools\python"
set "UV_CACHE_DIR=%APP_DIR%.uv-cache"
set "TORCH_HOME=%APP_DIR%cache\models"
set "KTVIBES_OPEN_BROWSER=1"
rem Setup records which PyTorch build it installed (CPU without an NVIDIA GPU); keep that one.
set "UV_GROUPS=--no-dev --no-group cu128 --group cpu"
if exist "%APP_DIR%uv-groups.txt" (
    "%SystemRoot%\System32\findstr.exe" /x /c:"--no-dev" "%APP_DIR%uv-groups.txt" >nul && set "UV_GROUPS=--no-dev"
)
cd /d "%APP_DIR%"
"%APP_DIR%tools\uv\uv.exe" run --locked %UV_GROUPS% ktvibes
