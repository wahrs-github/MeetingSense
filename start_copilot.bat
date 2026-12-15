@echo off
cd /d "%~dp0"

if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" (
    start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" "%~dp0start_copilot.py"
    exit /b 0
)

start "" pythonw "%~dp0start_copilot.py"
exit /b 0
