@echo off
chcp 65001 >nul
title 会议助手与对话记忆一键打包工具
python "%~dp0package_migration.py"
pause
