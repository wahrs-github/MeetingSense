# -*- coding: utf-8 -*-
# MeetingSense v1.5.0 Portable Builder (Windows 11 x64 / Intel Nova Lake 64GB ready)
param(
    [string]$OutDir = "C:\Users\PTL326\Desktop\T1\MeetingSense_Portable_v1.5.0",
    [string]$PythonDir = "$env:LOCALAPPDATA\Programs\Python\Python312"
)

$ErrorActionPreference = "Stop"
$SrcRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=== Building MeetingSense Portable -> $OutDir ==="
if (Test-Path $OutDir) {
    Remove-Item -Recurse -Force $OutDir
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# 1. Root launcher & docs
$rootFiles = @(
    "start_copilot.py",
    "start_copilot.bat",
    "启动_MeetingSense.vbs",
    "deploy_check.py",
    "一键部署_创建桌面快捷方式.bat",
    "部署与迁移SOP.md",
    "requirements.txt",
    "README.md"
)
foreach ($rf in $rootFiles) {
    $src = Join-Path $SrcRoot $rf
    if (Test-Path $src) {
        Copy-Item $src (Join-Path $OutDir $rf) -Force
    }
}

# 2. Copy meeting_copilot (exclude personal data/, ov_cache/, __pycache__, and all .gguf which we handle selectively)
Write-Host "[1/4] Copying meeting_copilot code, ffmpeg, llama-server, and small models..."
$mcSrc = Join-Path $SrcRoot "meeting_copilot"
$mcDst = Join-Path $OutDir "meeting_copilot"
& robocopy $mcSrc $mcDst /E /MT:8 /NFL /NDL /NJH /NJS /NC /NS `
    /XD "__pycache__" "data" "ov_cache" "whisper" "sherpa-onnx-paraformer-zh-small-2024-03-09" `
    /XF "*.gguf" "*.pyc" "*.log" "*.bak" "*.tar.bz2" | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy meeting_copilot failed with code $LASTEXITCODE" }

# 3. Link active Qwen4-35B-A3B shards (0 extra space on NTFS; real full files when copied to USB/SSD)
Write-Host "[2/4] Linking active Qwen4-35B-A3B model shards (excluding old Qwen3.6/3.8)..."
$llmSrc = Join-Path $mcSrc "models\llm"
$llmDst = Join-Path $mcDst "models\llm"
New-Item -ItemType Directory -Force -Path $llmDst | Out-Null
$activeGgufs = Get-ChildItem $llmSrc -Filter "Qwen4*.gguf"
if (-not $activeGgufs) {
    $activeGgufs = Get-ChildItem $llmSrc -Filter "*.gguf" | Sort-Object LastWriteTime -Descending | Select-Object -First 2
}
foreach ($g in $activeGgufs) {
    $dstFile = Join-Path $llmDst $g.Name
    cmd /c mklink /H "$dstFile" "$($g.FullName)" | Out-Null
    Write-Host "  Linked $($g.Name) ($([math]::Round($g.Length/1GB, 2)) GB)"
}

# 4. Bundle cached offline Faster-Whisper models if present
Write-Host "[3/4] Bundling offline Faster-Whisper models (if cached)..."
$cacheRoot = Join-Path $env:USERPROFILE ".cache\modelscope\models"
foreach ($pair in @(
    @("Systran--faster-whisper-small\snapshots\master", "faster-whisper-small"),
    @("Systran--faster-whisper-medium\snapshots\master", "faster-whisper-medium")
)) {
    $wSrc = Join-Path $cacheRoot $pair[0]
    $wDst = Join-Path $mcDst ("models\" + $pair[1])
    if (Test-Path (Join-Path $wSrc "model.bin")) {
        & robocopy $wSrc $wDst /E /MT:8 /NFL /NDL /NJH /NJS /NC /NS | Out-Null
        Write-Host "  Bundled $($pair[1])"
    }
}

# 5. Bundle portable Python 3.12 runtime
Write-Host "[4/4] Bundling portable Python 3.12 runtime (this takes ~15-30s)..."
$pyDst = Join-Path $OutDir "runtime\python"
& robocopy $PythonDir $pyDst /E /MT:16 /NFL /NDL /NJH /NJS /NC /NS `
    /XD "__pycache__" "Doc" "Tools" "tcl" "test" "tests" "idlelib" "tkinter" "turtledemo" `
    /XF "*.pyc" "*.pdb" | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy Python312 failed with code $LASTEXITCODE" }

# Ensure clean empty ov_cache dir
New-Item -ItemType Directory -Force -Path (Join-Path $mcDst "models\ov_cache") | Out-Null

Write-Host "=== Portable package ready at: $OutDir ==="
