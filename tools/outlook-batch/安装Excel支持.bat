@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
    python -m pip install --user "openpyxl>=3.1,<4"
) else (
    py -3 -m pip install --user "openpyxl>=3.1,<4"
)
pause
