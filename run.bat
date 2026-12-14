@echo off
rem LiveClipper - live stream highlight clipper with subtitles.
rem Usage:  run.bat doctor | run.bat live -c streamer | run.bat file video.mp4 | run.bat review
rem Uses this folder's own .venv / tools / cache once setup.bat has been run here;
rem until then it borrows them from the parent AutoClipper folder.
setlocal
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "FF=%ROOT%tools\ffmpeg\bin"
set "HF=%ROOT%cache\huggingface"
if not exist "%PY%" set "PY=%ROOT%..\.venv\Scripts\python.exe"
if not exist "%FF%\ffmpeg.exe" set "FF=%ROOT%..\tools\ffmpeg\bin"
if not exist "%HF%" if exist "%ROOT%..\cache\huggingface" set "HF=%ROOT%..\cache\huggingface"
for %%P in ("%PY%") do set "PATH=%FF%;%%~dpP;%PATH%"
set "HF_HOME=%HF%"
set "PIP_CACHE_DIR=%ROOT%cache\pip"
set "TEMP=%ROOT%cache\tmp"
set "TMP=%ROOT%cache\tmp"
set "PYTHONUTF8=1"
if not exist "%ROOT%cache\tmp" mkdir "%ROOT%cache\tmp"
if not exist "%PY%" (
  echo Run setup.bat first.
  exit /b 1
)
cd /d "%ROOT%"
"%PY%" -m liveclipper %*
