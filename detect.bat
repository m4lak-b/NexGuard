@echo off
REM NexGuard camera detector (Windows). Examples:
REM   detect.bat --source campus_clip.mp4 --start-time 2026-11-25T22:30:00 --show
REM   detect.bat --source 0 --show
cd /d "%~dp0"
if not exist .venv\.installed (echo Run start.bat once first to install NexGuard. & pause & exit /b 1)
call .venv\Scripts\activate.bat
python -m nexguard.detector %*
