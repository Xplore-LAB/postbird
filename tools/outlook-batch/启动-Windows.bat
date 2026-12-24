@echo off
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
    py -3 send.py
    if errorlevel 1 pause
    exit /b
)
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3 is required. Install Python 3 with Tkinter and try again.
    pause
    exit /b 1
)
python send.py
if errorlevel 1 pause
