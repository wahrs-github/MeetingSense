@echo off
chcp 65001 >nul
echo ==================================================
echo   Meeting Assistant 智能会议助手 Web 控制面板
echo ==================================================

set SERVER_URL=http://127.0.0.1:8765
set PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe
set SERVER_SCRIPT=%USERPROFILE%\.gemini\config\plugins\meeting-assistant\web\server.py

netstat -ano | findstr /R /C:":8765 .*LISTENING" >nul
if %errorlevel% neq 0 (
    echo [1/2] 正在启动会议助手后台引擎...
    if exist "%PYTHON_EXE%" (
        start "" "%PYTHON_EXE%" "%SERVER_SCRIPT%"
    ) else (
        start "" pythonw "%SERVER_SCRIPT%"
    )
    timeout /t 2 /nobreak >nul
) else (
    echo [1/2] 会议助手服务已在运行中。
)

echo [2/2] 正在打开控制面板页面...
start %SERVER_URL%
exit /b 0
