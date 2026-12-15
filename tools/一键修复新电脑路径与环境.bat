@echo off
chcp 65001 >nul
title Antigravity 新电脑环境一键修复工具

echo ====================================================
echo        正在修复 Antigravity 跨电脑迁移路径与环境...
echo ====================================================
echo.

:: 1. 检查 Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未检测到 Python 环境！
    echo 请先在新电脑上安装 Python (建议 3.10 或 3.11)，并务必勾选 "Add Python to PATH"。
    echo.
    pause
    exit /b 1
)

:: 2. 运行 Python 自动化修复脚本
python "%~dp0一键修复新电脑环境.py"

echo.
echo 按任意键退出...
pause >nul
