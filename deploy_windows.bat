@echo off
chcp 65001 >nul
cd /d "%~dp0"
title MeetingSense v1.5.2 源码一键部署（方案 2）

echo ========================================================
echo   MeetingSense 源码轻量一键部署（Python 3.12）
echo ========================================================
echo.

set "PY_EXE="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
) else (
    for /f "delims=" %%P in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%P"
)
if "%PY_EXE%"=="" (
    for %%I in (python.exe) do set "PY_EXE=%%~$PATH:I"
)

if "%PY_EXE%"=="" (
    echo [ERROR] 未检测到 Python 3.12！
    echo 请先安装 Python 3.12 (64-bit) 并勾选 "Add python.exe to PATH":
    echo   https://www.python.org/downloads/release/python-31210/
    echo.
    pause
    exit /b 1
)

echo [1/3] 检测到 Python 解释器: %PY_EXE%
"%PY_EXE%" -c "import sys; assert sys.version_info >= (3, 12), f'需要 Python 3.12+, 当前 {sys.version}'; print('      版本校验通过:', sys.version.split()[0])"
if errorlevel 1 (
    echo [WARN] 建议使用 Python 3.12（64-bit）以获得最佳 OpenVINO / PySide6 / sherpa-onnx 兼容性。
)

echo.
echo [2/3] 正在安装 / 更新核心依赖（requirements.txt）...
"%PY_EXE%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple --quiet 2>nul
"%PY_EXE%" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo [WARN] 清华镜像源安装受限，正在尝试官方 PyPI 源重试...
    "%PY_EXE%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [FAIL] 依赖安装失败，请检查网络连接或参考《部署与迁移SOP.md》。
        pause
        exit /b 1
    )
)

echo.
echo [3/3] 运行硬件 / NPU / 模型自检并创建桌面快捷方式...
"%PY_EXE%" "%~dp0deploy_check.py" --clean-cache --create-shortcut
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)

echo.
set /p LAUNCH="部署完成！是否立即启动 MeetingSense？(Y/N，直接回车启动): "
if /i "%LAUNCH%"=="" goto :DO_LAUNCH
if /i "%LAUNCH%"=="Y" goto :DO_LAUNCH
exit /b 0

:DO_LAUNCH
wscript.exe "%~dp0启动_MeetingSense.vbs"
exit /b 0
