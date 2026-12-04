@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python 3.11 first: https://www.python.org/downloads/ & pause & exit /b 1)
if not exist .venv-demo\.installed (
  echo Installing lightweight NexGuard browser-demo dependencies...
  python -m venv .venv-demo || goto :err
  call .venv-demo\Scripts\activate.bat || goto :err
  python -m pip install -r requirements-demo.txt || goto :err
  type nul > .venv-demo\.installed
) else (
  call .venv-demo\Scripts\activate.bat || goto :err
)
echo Open http://localhost:8888 once the server starts.
echo This launcher supports browser detection, not the separate Python YOLO process.
python -m nexguard.server %*
pause
exit /b 0
:err
echo Installation failed. Read the error above, and check Python and your internet connection.
pause
exit /b 1
