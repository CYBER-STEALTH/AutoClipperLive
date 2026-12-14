@echo off
rem Find a streamer's webcam box: opens a page where you drag a box over the webcam,
rem previews the layouts and saves facecam: [x, y, w, h] into config.yaml.
setlocal
set "SRC="
set /p "SRC=Channel name from config.yaml, stream link, or video file: "
if "%SRC%"=="" exit /b
call "%~dp0run.bat" facecam "%SRC%"
pause
