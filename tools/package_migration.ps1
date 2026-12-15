# -*- coding: utf-8 -*-
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$userProfile = [System.Environment]::GetFolderPath('UserProfile')
$dest = Join-Path $userProfile "Desktop\MeetingAssistant_Migration_Pack"

Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "     正在打包会议助手项目、离线模型与完整对话记忆...   " -ForegroundColor Cyan
Write-Host "====================================================" -ForegroundColor Cyan

if (Test-Path $dest) {
    Write-Host "清理旧打包文件夹..." -ForegroundColor Gray
    Remove-Item -Recurse -Force $dest
}

New-Item -ItemType Directory -Path "$dest\1_插件代码_Plugin\meeting-assistant" -Force | Out-Null
New-Item -ItemType Directory -Path "$dest\2_工作区与脚本_Workspace\T1" -Force | Out-Null
New-Item -ItemType Directory -Path "$dest\3_对话记录与记忆_Conversation\brain\2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed" -Force | Out-Null
New-Item -ItemType Directory -Path "$dest\3_对话记录与记忆_Conversation\annotations" -Force | Out-Null
New-Item -ItemType Directory -Path "$dest\3_对话记录与记忆_Conversation\conversations" -Force | Out-Null
New-Item -ItemType Directory -Path "$dest\4_离线AI模型_Models\Systran--faster-whisper-small" -Force | Out-Null

# 1. 复制插件代码
$pluginSrc = "$userProfile\.gemini\config\plugins\meeting-assistant"
if (Test-Path $pluginSrc) {
    Write-Host "[1/4] 复制插件核心代码与网页应用 (meeting-assistant)..." -ForegroundColor Green
    Copy-Item -Path "$pluginSrc\*" -Destination "$dest\1_插件代码_Plugin\meeting-assistant" -Recurse -Force
}

# 2. 复制工作区
$wsSrc = "$userProfile\Desktop\T1"
if (Test-Path $wsSrc) {
    Write-Host "[2/4] 复制工作区脚本与录制纪要库 (T1)..." -ForegroundColor Green
    Copy-Item -Path "$wsSrc\*" -Destination "$dest\2_工作区与脚本_Workspace\T1" -Recurse -Force
}

# 3. 复制对话记录
Write-Host "[3/4] 复制本次完整对话记录与记忆 (2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed)..." -ForegroundColor Green
$brainSrc = "$userProfile\.gemini\antigravity\brain\2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed"
if (Test-Path $brainSrc) {
    Copy-Item -Path "$brainSrc\*" -Destination "$dest\3_对话记录与记忆_Conversation\brain\2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed" -Recurse -Force
}

$annFile = "$userProfile\.gemini\antigravity\annotations\2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed.pbtxt"
if (Test-Path $annFile) {
    Copy-Item -Path $annFile -Destination "$dest\3_对话记录与记忆_Conversation\annotations\" -Force
}

$convFiles = Get-ChildItem -Path "$userProfile\.gemini\antigravity\conversations" -Filter "2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed.db*" -ErrorAction SilentlyContinue
foreach ($f in $convFiles) {
    Copy-Item -Path $f.FullName -Destination "$dest\3_对话记录与记忆_Conversation\conversations\" -Force
}

# 4. 复制离线 AI 模型
$modelSrc = "$userProfile\.cache\modelscope\models\Systran--faster-whisper-small"
if (Test-Path $modelSrc) {
    Write-Host "[4/4] 复制离线 Faster-Whisper-Small 语音模型 (~484MB)..." -ForegroundColor Green
    Copy-Item -Path "$modelSrc\*" -Destination "$dest\4_离线AI模型_Models\Systran--faster-whisper-small" -Recurse -Force
}

# 在打包目录中写入恢复脚本
$restorePs1Lines = @(
    '# -*- coding: utf-8 -*-',
    '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8',
    '$userProfile = [System.Environment]::GetFolderPath("UserProfile")',
    '$baseDir = $PSScriptRoot',
    '',
    'Write-Host "====================================================" -ForegroundColor Cyan',
    'Write-Host "     正在将项目与对话记录一键恢复到新机器当前用户...    " -ForegroundColor Cyan',
    'Write-Host "====================================================" -ForegroundColor Cyan',
    '',
    '# 1. 恢复插件代码',
    'Write-Host "[1/4] 安装插件核心代码到 $userProfile\.gemini\config\plugins\meeting-assistant ..." -ForegroundColor Green',
    '$targetPlugin = "$userProfile\.gemini\config\plugins\meeting-assistant"',
    'New-Item -ItemType Directory -Path $targetPlugin -Force | Out-Null',
    'Copy-Item -Path "$baseDir\1_插件代码_Plugin\meeting-assistant\*" -Destination $targetPlugin -Recurse -Force',
    '',
    '# 2. 恢复工作区',
    'Write-Host "[2/4] 恢复工作区到 $userProfile\Desktop\T1 ..." -ForegroundColor Green',
    '$targetWs = "$userProfile\Desktop\T1"',
    'New-Item -ItemType Directory -Path $targetWs -Force | Out-Null',
    'Copy-Item -Path "$baseDir\2_工作区与脚本_Workspace\T1\*" -Destination $targetWs -Recurse -Force',
    '',
    '# 3. 恢复对话记录与记忆库',
    'Write-Host "[3/4] 恢复 Antigravity 对话记录与记忆库 ..." -ForegroundColor Green',
    '$targetBrain = "$userProfile\.gemini\antigravity\brain\2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed"',
    'New-Item -ItemType Directory -Path $targetBrain -Force | Out-Null',
    'Copy-Item -Path "$baseDir\3_对话记录与记忆_Conversation\brain\2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed\*" -Destination $targetBrain -Recurse -Force',
    '',
    '$targetAnn = "$userProfile\.gemini\antigravity\annotations"',
    'New-Item -ItemType Directory -Path $targetAnn -Force | Out-Null',
    'Copy-Item -Path "$baseDir\3_对话记录与记忆_Conversation\annotations\*" -Destination $targetAnn -Force',
    '',
    '$targetConv = "$userProfile\.gemini\antigravity\conversations"',
    'New-Item -ItemType Directory -Path $targetConv -Force | Out-Null',
    'Copy-Item -Path "$baseDir\3_对话记录与记忆_Conversation\conversations\*" -Destination $targetConv -Force',
    '',
    '# 4. 恢复离线 AI 模型',
    'Write-Host "[4/4] 恢复离线 Faster-Whisper 模型到本地缓存 ..." -ForegroundColor Green',
    '$targetModel = "$userProfile\.cache\modelscope\models\Systran--faster-whisper-small"',
    'New-Item -ItemType Directory -Path $targetModel -Force | Out-Null',
    'Copy-Item -Path "$baseDir\4_离线AI模型_Models\Systran--faster-whisper-small\*" -Destination $targetModel -Recurse -Force',
    '',
    'Write-Host ""',
    'Write-Host "====================================================" -ForegroundColor Cyan',
    'Write-Host "[成功] 所有代码、模型、工作区与对话历史已完整恢复！" -ForegroundColor Green',
    'Write-Host "====================================================" -ForegroundColor Cyan',
    'Write-Host ""',
    'Write-Host "请确保新机器已配置好 Python 环境，并安装了依赖：" -ForegroundColor Yellow',
    'Write-Host "pip install faster-whisper modelscope fastapi uvicorn pydantic python-multipart numpy scipy sounddevice opencv-python" -ForegroundColor Yellow',
    'Write-Host "以及安装了 ffmpeg 并加入系统环境变量 PATH。" -ForegroundColor Yellow',
    'Write-Host ""',
    'pause'
)
$restorePs1 = $restorePs1Lines -join "`r`n"
Set-Content -Path "$dest\restore.ps1" -Value $restorePs1 -Encoding UTF8

$restoreBatLines = @(
    '@echo off',
    'chcp 65001 >nul',
    'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0restore.ps1"',
    'pause'
)
$restoreBat = $restoreBatLines -join "`r`n"
Set-Content -Path "$dest\在新电脑上一键恢复.bat" -Value $restoreBat -Encoding OEM

$readmeLines = @(
    '====================================================',
    'Antigravity 智能会议助手与对话记忆 - 迁移包说明',
    '====================================================',
    '',
    '【包内包含内容】：',
    '1. 1_插件代码_Plugin\meeting-assistant:',
    '   完整的会议助手插件源码、FastAPI 服务、深色 Web 控制台、离线 face-api 深度人脸识别模型。',
    '2. 2_工作区与脚本_Workspace\T1:',
    '   日常工作目录，包含启动/停止批处理脚本、已录制的音视频文件和生成的 Markdown 智能会议纪要。',
    '3. 3_对话记录与记忆_Conversation:',
    '   本次与 Antigravity AI 助手的全部对话历史（会话 ID: 2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed）、',
    '   执行思考过程、交互日志与记忆数据库。',
    '4. 4_离线AI模型_Models:',
    '   已缓存的 Systran/faster-whisper-small 高精度离线中文语音大模型 (~484MB)。',
    '',
    '【在新电脑上的使用步骤】：',
    '步骤 1：将本文件夹（MeetingAssistant_Migration_Pack）拷贝到新电脑上；',
    '步骤 2：鼠标双击运行：',
    '        👉 [在新电脑上一键恢复.bat]',
    '        脚本会自动将插件、模型、工作区、对话记忆一键拷贝到新电脑对应的目录中。',
    '步骤 3：在新电脑上确保已安装 Python（推荐 3.10 ~ 3.12）并运行：',
    '        pip install faster-whisper modelscope fastapi uvicorn pydantic python-multipart numpy scipy sounddevice opencv-python',
    '步骤 4：确保新电脑安装了 ffmpeg 并加入系统环境变量 PATH；',
    '步骤 5：打开新电脑桌面的 T1 目录，双击 [启动会议助手.bat]，即可直接在浏览器畅享会议录制与实时转写！',
    '        打开新电脑上的 Antigravity IDE，即可看到我们的全部对话历史！'
)
$readmeText = $readmeLines -join "`r`n"
Set-Content -Path "$dest\README_迁移指南.txt" -Value $readmeText -Encoding UTF8

Write-Host ""
Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "打包成功！已生成到桌面：" -ForegroundColor Green
Write-Host $dest -ForegroundColor Yellow
Write-Host "您可以直接把桌面上的 MeetingAssistant_Migration_Pack 文件夹拷入 U 盘或传到新电脑！" -ForegroundColor Green
Write-Host "====================================================" -ForegroundColor Cyan
