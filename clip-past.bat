@echo off
rem Clip a finished stream. Paste a Twitch VOD / YouTube video link, or type a channel name from config.yaml.
setlocal
set "SRC="
set /p "SRC=Past stream link or channel name: "
if "%SRC%"=="" exit /b
echo %SRC% | findstr /i "http" >nul
if not errorlevel 1 goto :url
set "N="
set /p "N=How many of its newest past streams? [1]: "
if "%N%"=="" set "N=1"
call "%~dp0run.bat" past -c %SRC% --last %N%
goto :end
:url
call "%~dp0run.bat" past "%SRC%"
:end
pause
