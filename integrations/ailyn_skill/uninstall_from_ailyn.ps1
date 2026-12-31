# -*- coding: utf-8 -*-
# One-click uninstaller: cleanly removes MeetingSense Skill & AGENTS.md rule block from 亿灵 (Ailyn · Agent OS)
param(
    [string]$AilynAgentDir = (Join-Path $env:USERPROFILE ".ailyn\agent")
)

$ErrorActionPreference = "Stop"
$SkillDst = Join-Path $AilynAgentDir "skills\meetingsense"
$RegFile = Join-Path $AilynAgentDir "skills.json"
$AgentsFile = Join-Path $AilynAgentDir "AGENTS.md"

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

if (Test-Path $AgentsFile) {
    $existing = [System.IO.File]::ReadAllText($AgentsFile, [System.Text.Encoding]::UTF8)
    $pattern = '(?s)\r?\n*<!-- MEETINGSENSE_AILYN_RULE_START -->.*?<!-- MEETINGSENSE_AILYN_RULE_END -->\r?\n*'
    if ([regex]::IsMatch($existing, $pattern)) {
        $cleaned = [regex]::Replace($existing, $pattern, "`n`n").Trim()
        if ($cleaned.Length -gt 0) { $cleaned += "`n" }
        [System.IO.File]::WriteAllText($AgentsFile, $cleaned, [System.Text.UTF8Encoding]::new($false))
        Write-Host "[OK] 已从 $AgentsFile 无痕移除 MeetingSense 全局规则块"
    }
}

Write-Host "`n[OK] 已从亿灵中彻底清理 MeetingSense Skill 与全局规则（重启亿灵生效）。"
