@echo off
setlocal
cd /d "%~dp0"
set "ROOT=%~dp0"
rem Keep every cache inside this folder
set "PIP_CACHE_DIR=%ROOT%cache\pip"
set "TEMP=%ROOT%cache\tmp"
set "TMP=%ROOT%cache\tmp"
if not exist "%ROOT%cache\tmp" mkdir "%ROOT%cache\tmp"
echo.
echo ==== LiveClipper setup - everything is installed inside %ROOT% ====
echo.

rem ---------- 1. Portable Python 3.12 (tools\python) + virtual environment (.venv) ----------
rem No system-wide Python install: a self-contained CPython build is unpacked into this folder.
if exist ".venv\Scripts\python.exe" goto :have_venv
if exist "tools\python\python.exe" goto :have_python
echo [1/4] Downloading portable Python 3.12 to tools\python (about 47 MB) ...
if not exist tools mkdir tools
curl.exe -L --fail -o tools\python.tar.gz "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/cpython-3.12.16%%2B20261110-x86_64-pc-windows-msvc-install_only.tar.gz" || (echo [X] Python download failed & pause & exit /b 1)
tar -xzf tools\python.tar.gz -C tools || (echo [X] Python unpack failed & pause & exit /b 1)
del tools\python.tar.gz >nul 2>&1
:have_python
echo [1/4] Creating .venv ...
"%ROOT%tools\python\python.exe" -m venv .venv || (echo [X] venv failed & pause & exit /b 1)
:have_venv
set "VPY=%ROOT%.venv\Scripts\python.exe"

rem ---------- 2. AutoClipper + dependencies ----------
echo [2/4] Installing LiveClipper and its Python packages ...
"%VPY%" -m pip install --upgrade pip --quiet
"%VPY%" -m pip install -e ".[youtube]" --quiet || (echo [X] pip install failed & pause & exit /b 1)

rem ---------- 3. CUDA libraries for GPU captions (inside .venv, not system-wide) ----------
where nvidia-smi >nul 2>&1
if errorlevel 1 (
  echo [3/4] No NVIDIA driver found - skipping GPU libraries, CPU mode will be used.
) else (
  echo [3/4] Installing CUDA 12 cuBLAS + cuDNN 9 into .venv for GPU captions - about 1.5 GB ...
  "%VPY%" -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10" --quiet || echo [!] GPU libraries failed; captions will run on CPU.
)

rem ---------- 4. Portable ffmpeg (tools\ffmpeg) ----------
if exist "tools\ffmpeg\bin\ffmpeg.exe" goto :have_ff
echo [4/4] Downloading portable ffmpeg (with NVENC) to tools\ffmpeg ...
if not exist tools mkdir tools
rem gyan.dev first (smaller, ~100 MB); GitHub mirror (BtbN, ~200 MB) if it is down
curl.exe -L --fail --retry 3 --retry-delay 5 -o tools\ffmpeg.zip https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip
if errorlevel 1 (
  echo     gyan.dev unavailable - trying the GitHub mirror instead ...
  curl.exe -L --fail --retry 3 --retry-delay 5 -o tools\ffmpeg.zip https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip || (echo [X] ffmpeg download failed from both sources - check your internet and run setup.bat again & pause & exit /b 1)
)
tar -xf tools\ffmpeg.zip -C tools || (echo [X] ffmpeg unzip failed & pause & exit /b 1)
for /d %%d in (tools\ffmpeg-*) do move "%%d" tools\ffmpeg >nul
del tools\ffmpeg.zip >nul 2>&1
:have_ff

if not exist config.yaml copy config.example.yaml config.yaml >nul

echo.
echo ==== Setup done. Checking your hardware: ====
call "%ROOT%run.bat" doctor
echo.
echo Next: edit config.yaml (channels), then double-click start-live.bat or run:  run.bat live -c ^<twitch_name^>
pause
