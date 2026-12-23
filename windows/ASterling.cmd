@echo off
setlocal
set "python=%~dp0..\.venv\Scripts\pythonw.exe"
if not exist "%python%" set "python=%~dp0..\.venv\pythonw.exe"
if not exist "%python%" (
    echo Set up the Windows development environment in CONTRIBUTING.md first.
    pause
    exit /b 1
)
start "" "%python%" "%~dp0app.py" %*
