@echo off
chcp 65001 >nul
cd /d "%~dp0"
title MeetingSense v1.5.0 一键部署与硬件自检

set "PY_EXE="
if exist "%~dp0runtime\python\python.exe" (
    set "PY_EXE=%~dp0runtime\python\python.exe"
    set "PYTHONHOME=%~dp0runtime\python"
    set "PYTHONPATH=%~dp0"
) else if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
) else (
    for %%I in (python.exe) do set "PY_EXE=%%~$PATH:I"
)

if "%PY_EXE%"=="" (
    echo [ERROR] 未找到内置便携 Python 或系统 Python 3.12。
    echo 请确认 runtime\python 目录完整，或先安装 Python 3.12 后重试。
    pause
    exit /b 1
)

"%PY_EXE%" "%~dp0deploy_check.py" --clean-cache --create-shortcut
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)

echo.
set /p LAUNCH="是否立即启动 MeetingSense？(Y/N，直接回车启动): "
if /i "%LAUNCH%"=="" goto :DO_LAUNCH
if /i "%LAUNCH%"=="Y" goto :DO_LAUNCH
exit /b 0

:DO_LAUNCH
wscript.exe "%~dp0启动_MeetingSense.vbs"
exit /b 0
