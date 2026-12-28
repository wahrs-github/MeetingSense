# -*- coding: utf-8 -*-
# One-click installer: installs MeetingSense Skill into 亿灵 (Ailyn · Agent OS)
# Safe & reversible: backs up ~/.ailyn/agent/skills.json before modifying.
param(
    [string]$AilynAgentDir = (Join-Path $env:USERPROFILE ".ailyn\agent"),
    [string]$MeetingSenseRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
)

$ErrorActionPreference = "Stop"
$SkillSrc = Join-Path $PSScriptRoot "meetingsense"
$SkillDst = Join-Path $AilynAgentDir "skills\meetingsense"
$RegFile = Join-Path $AilynAgentDir "skills.json"
$BackupFile = Join-Path $AilynAgentDir "skills.json.bak_before_meetingsense"

if (-not (Test-Path $AilynAgentDir)) {
    throw "未检测到亿灵配置目录: $AilynAgentDir （请先安装并运行过一次亿灵 Ailyn）"
}

Write-Host "[1/3] 安装 meetingsense Skill 文件到 $SkillDst ..."
if (Test-Path $SkillDst) {
    Remove-Item -Recurse -Force $SkillDst
}
New-Item -ItemType Directory -Force -Path $SkillDst | Out-Null
Copy-Item -Recurse -Force "$SkillSrc\*" $SkillDst

# Update config.json with current MeetingSense root path & SKILL.md script path
$cfgPath = Join-Path $SkillDst "config.json"
$cfgObj = @{ meetingsense_root = $MeetingSenseRoot; data_dir = "" }
[System.IO.File]::WriteAllText($cfgPath, ($cfgObj | ConvertTo-Json -Depth 4), [System.Text.UTF8Encoding]::new($false))

$scriptFwd = (Join-Path $SkillDst "scripts\meetingsense_cli.py").Replace("\", "/")
$skillMdPath = Join-Path $SkillDst "SKILL.md"
$mdText = [System.IO.File]::ReadAllText($skillMdPath, [System.Text.Encoding]::UTF8)
$mdText = $mdText -replace 'C:/Users/PTL326/\.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli\.py', $scriptFwd
[System.IO.File]::WriteAllText($skillMdPath, $mdText, [System.Text.UTF8Encoding]::new($false))

Write-Host "[2/3] 在 $RegFile 中注册启用 meetingsense ..."
if (Test-Path $RegFile) {
    if (-not (Test-Path $BackupFile)) {
        Copy-Item $RegFile $BackupFile -Force
        Write-Host "      已备份原配置 -> $BackupFile"
    }
    $reg = Get-Content $RegFile -Raw -Encoding UTF8 | ConvertFrom-Json
} else {
    $reg = [PSCustomObject]@{
        schema_version = "deepagents-skill-registry.v1"
        version = 1
        skills = [PSCustomObject]@{}
    }
}

$entry = [PSCustomObject]@{ enabled = $true; name = "meetingsense" }
if ($reg.skills.PSObject.Properties["meetingsense"]) {
    $reg.skills.meetingsense = $entry
} else {
    $reg.skills | Add-Member -MemberType NoteProperty -Name "meetingsense" -Value $entry
}
[System.IO.File]::WriteAllText($RegFile, ($reg | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))

Write-Host "[3/3] 冒烟测试 meetingsense_cli.py ..."
$ailynPy = "$env:LOCALAPPDATA\Programs\Ailyn\resources\skill_runtime\python\python.exe"
$pyExe = if (Test-Path $ailynPy) { $ailynPy } elseif (Test-Path "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe") { "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" } else { "python" }
& $pyExe (Join-Path $SkillDst "scripts\meetingsense_cli.py") status
if ($LASTEXITCODE -ne 0) { throw "Smoke test failed!" }

Write-Host "`n[OK] MeetingSense Skill 已成功注册到亿灵 Ailyn！重启亿灵后即可对话调用。"
