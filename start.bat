@echo off
REM NexGuard - start the server and open the dashboard (Windows)
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.10 or newer is required: https://www.python.org/downloads/ & pause & exit /b 1)
REM .venv\.installed is written only after a complete install, so an interrupted install is redone
if not exist .venv\.installed (
  echo Installing NexGuard ^(first run^). This can take several minutes...
  python -m venv .venv || goto :err
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip
  pip install -r requirements.txt || goto :err
  type nul > .venv\.installed
) else (
  call .venv\Scripts\activate.bat
)
start "" cmd /c "timeout /t 4 >nul & start http://localhost:8888"
echo Dashboard: http://localhost:8888   (close this window to stop the server)
python -m nexguard.server %*
pause
exit /b 0
:err
echo Installation failed - see the messages above.
pause
exit /b 1
