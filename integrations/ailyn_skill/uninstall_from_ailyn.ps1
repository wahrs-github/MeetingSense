# -*- coding: utf-8 -*-
# One-click uninstaller: cleanly removes MeetingSense Skill from 亿灵 (Ailyn · Agent OS)
param(
    [string]$AilynAgentDir = (Join-Path $env:USERPROFILE ".ailyn\agent")
)

$ErrorActionPreference = "Stop"
$SkillDst = Join-Path $AilynAgentDir "skills\meetingsense"
$RegFile = Join-Path $AilynAgentDir "skills.json"

if (Test-Path $SkillDst) {
    Remove-Item -Recurse -Force $SkillDst
    Write-Host "[OK] 已删除技能目录: $SkillDst"
} else {
    Write-Host "[INFO] 技能目录不存在，无需删除: $SkillDst"
}

if (Test-Path $RegFile) {
    $reg = Get-Content $RegFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($reg.skills -and $reg.skills.PSObject.Properties["meetingsense"]) {
        $reg.skills.PSObject.Properties.Remove("meetingsense")
        [System.IO.File]::WriteAllText($RegFile, ($reg | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
        Write-Host "[OK] 已从 $RegFile 移除 meetingsense 注册项"
    }
}

Write-Host "`n[OK] 已从亿灵中彻底清理 MeetingSense Skill（重启亿灵生效）。"
