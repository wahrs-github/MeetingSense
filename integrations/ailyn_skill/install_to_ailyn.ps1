# -*- coding: utf-8 -*-
# One-click installer: installs MeetingSense Skill + global AGENTS.md fast-path rules into 亿灵 (Ailyn · Agent OS)
# Safe & reversible: backs up ~/.ailyn/agent/skills.json and ~/.ailyn/agent/AGENTS.md before modifying.
param(
    [string]$AilynAgentDir = (Join-Path $env:USERPROFILE ".ailyn\agent"),
    [string]$MeetingSenseRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
)

$ErrorActionPreference = "Stop"
$SkillSrc = Join-Path $PSScriptRoot "meetingsense"
$SkillDst = Join-Path $AilynAgentDir "skills\meetingsense"
$RegFile = Join-Path $AilynAgentDir "skills.json"
$BackupFile = Join-Path $AilynAgentDir "skills.json.bak_before_meetingsense"
$AgentsFile = Join-Path $AilynAgentDir "AGENTS.md"
$AgentsBackup = Join-Path $AilynAgentDir "AGENTS.md.bak_before_meetingsense"
$AgentsTpl = Join-Path $PSScriptRoot "AGENTS_MEETINGSENSE_BLOCK.md"

if (-not (Test-Path $AilynAgentDir)) {
    throw "未检测到亿灵配置目录: $AilynAgentDir （请先安装并运行过一次亿灵 Ailyn）"
}

Write-Host "[1/4] 安装 meetingsense Skill 文件到 $SkillDst ..."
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
$mdText = $mdText.Replace("C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py", $scriptFwd)
[System.IO.File]::WriteAllText($skillMdPath, $mdText, [System.Text.UTF8Encoding]::new($false))

Write-Host "[2/4] 在 $RegFile 中注册启用 meetingsense ..."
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

Write-Host "[3/4] 注入免关键字默认会议强规则到 $AgentsFile ..."
if (Test-Path $AgentsTpl) {
    if ((Test-Path $AgentsFile) -and (-not (Test-Path $AgentsBackup))) {
        Copy-Item $AgentsFile $AgentsBackup -Force
        Write-Host "      已备份原 AGENTS.md -> $AgentsBackup"
    }
    $block = [System.IO.File]::ReadAllText($AgentsTpl, [System.Text.Encoding]::UTF8)
    $block = $block.Replace("{{SCRIPT_PATH}}", $scriptFwd).Trim()
    $existing = if (Test-Path $AgentsFile) { [System.IO.File]::ReadAllText($AgentsFile, [System.Text.Encoding]::UTF8) } else { "" }
    $pattern = '(?s)<!-- MEETINGSENSE_AILYN_RULE_START -->.*?<!-- MEETINGSENSE_AILYN_RULE_END -->'
    if ([regex]::IsMatch($existing, $pattern)) {
        $evaluator = [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $block }
        $updated = [regex]::Replace($existing, $pattern, $evaluator)
    } elseif ([string]::IsNullOrWhiteSpace($existing)) {
        $updated = $block + "`n"
    } else {
        $updated = $existing.TrimEnd() + "`n`n" + $block + "`n"
    }
    [System.IO.File]::WriteAllText($AgentsFile, $updated, [System.Text.UTF8Encoding]::new($false))
}

Write-Host "[4/4] 冒烟测试 meetingsense_cli.py ..."
$ailynPy = "$env:LOCALAPPDATA\Programs\Ailyn\resources\skill_runtime\python\python.exe"
$pyExe = if (Test-Path $ailynPy) { $ailynPy } elseif (Test-Path "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe") { "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" } else { "python" }
& $pyExe (Join-Path $SkillDst "scripts\meetingsense_cli.py") status
if ($LASTEXITCODE -ne 0) { throw "Smoke test failed!" }

Write-Host "`n[OK] MeetingSense 已注册为亿灵默认会议引擎！重启亿灵后直接说「开始会议 / 结束会议」即可调用。"
