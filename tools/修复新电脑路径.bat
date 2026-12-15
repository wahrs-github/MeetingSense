@echo off
title Fix Antigravity Migration
echo ====================================================
echo       Fixing Antigravity Workspace Path...
echo ====================================================
echo.

:: 1. Create directory junction C:\Users\123 -> %USERPROFILE%
if not exist "C:\Users\123" (
    echo [*] Creating junction C:\Users\123 -^> %USERPROFILE% ...
    mklink /J "C:\Users\123" "%USERPROFILE%"
    if %errorlevel% neq 0 (
        echo [!] Requesting Administrator privilege...
        powershell -Command "Start-Process cmd -ArgumentList '/c mklink /J \"\"C:\Users\123\"\" \"\"%USERPROFILE%\"\"' -Verb RunAs -Wait"
    )
) else (
    echo [OK] Compatibility path C:\Users\123 already exists.
)

:: 2. Fix Antigravity Project JSON file using PowerShell
echo [*] Updating Antigravity project configuration...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Join-Path $env:USERPROFILE '.gemini\config\projects\ec4eb2ee-ab7e-4a3e-9ea2-c9939cca8f79.json'; if (Test-Path $p) { (Get-Content $p -Raw -Encoding UTF8) -replace 'Users/123/Desktop/T1', ('Users/' + $env:USERNAME + '/Desktop/T1') | Set-Content $p -Encoding UTF8; Write-Host '[OK] Project path updated successfully!' }"

:: 3. Check Python
echo.
echo ====================================================
echo       Checking Python Environment...
echo ====================================================
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [!] Python is NOT installed on this PC.
    echo [*] You can install Python automatically using:
    echo     winget install Python.Python.3.11
    echo     or download from https://www.python.org/downloads/
) else (
    echo [OK] Python is installed.
)

echo.
echo ====================================================
echo  Fix completed! Please restart Antigravity IDE.
echo ====================================================
pause
