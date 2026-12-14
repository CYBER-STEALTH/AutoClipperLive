@echo off
rem Opens the review page for approving / rejecting clips.
start "" http://localhost:8765
call "%~dp0run.bat" review
