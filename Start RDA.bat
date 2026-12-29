@echo off
setlocal
title RDA - Local Research Dashboard
cd /d "%~dp0"
if exist "desktop.public.json" (
    goto viewer
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" web_launcher.py %*
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo ERROR: Python 3.11 or newer was not found.
        echo Install Python or place a virtual environment in .venv.
        pause
        exit /b 1
    )
    python web_launcher.py %*
)
if errorlevel 1 (
    echo.
    echo RDA could not start. See the message above and WEB_UI.md.
    pause
    exit /b 1
)
endlocal
exit /b 0
:viewer
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.11 x64 is required for the local viewer launcher.
    pause
    exit /b 1
)
set "RDA_VIEWER_PY=python"
if exist ".viewer-venv\Scripts\python.exe" set "RDA_VIEWER_PY=.viewer-venv\Scripts\python.exe"
%RDA_VIEWER_PY% -c "import sys,cryptography; sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo Preparing viewer dependencies locally, without internet access...
    python -m venv .viewer-venv
    if errorlevel 1 goto viewerfailed
    .viewer-venv\Scripts\python.exe -m pip install --no-index --find-links wheels cryptography==49.0.0
    if errorlevel 1 goto viewerfailed
    set "RDA_VIEWER_PY=.viewer-venv\Scripts\python.exe"
)
%RDA_VIEWER_PY% desktop_launcher.py
if errorlevel 1 goto viewerfailed
exit /b 0
:viewerfailed
echo RDA viewer could not start. See RDA_1_1_INSTALL.md. No private data was opened by this launcher.
pause
exit /b 1
