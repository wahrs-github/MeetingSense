@echo off
cd /d "%~dp0"

if exist "%~dp0runtime\python\pythonw.exe" (
    set "PYTHONHOME=%~dp0runtime\python"
    set "PYTHONPATH=%~dp0"
    start "" "%~dp0runtime\python\pythonw.exe" "%~dp0start_copilot.py"
    exit /b 0
)

if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" "%~dp0start_copilot.py"
    exit /b 0
)

start "" pythonw "%~dp0start_copilot.py"
exit /b 0
