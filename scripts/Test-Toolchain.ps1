[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Failures = [System.Collections.Generic.List[string]]::new()

$Profiles = Get-ChildItem -LiteralPath (Join-Path $Root 'profiles') -Filter '*.json' -File
foreach ($ProfileFile in $Profiles) {
    try {
        $Profile = Get-Content -LiteralPath $ProfileFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $Profile.name) { $Failures.Add("Нет name: $($ProfileFile.Name)") }
        if (-not $Profile.version) { $Failures.Add("Нет version: $($ProfileFile.Name)") }
        foreach ($Entry in @($Profile.entries)) {
            $Source = Join-Path $Root ([string]$Entry.source)
            if (-not (Test-Path -LiteralPath $Source)) {
                $Failures.Add("Не найден source '$($Entry.source)' в $($ProfileFile.Name)")
            }
            if ([System.IO.Path]::IsPathRooted([string]$Entry.source) -or [System.IO.Path]::IsPathRooted([string]$Entry.target)) {
                $Failures.Add("Абсолютный путь в $($ProfileFile.Name): $($Entry.source) -> $($Entry.target)")
            }
        }
    }
    catch {
        $Failures.Add("Ошибка JSON $($ProfileFile.Name): $($_.Exception.Message)")
    }
}

$Skills = Get-ChildItem -LiteralPath (Join-Path $Root 'components/skills') -Directory
foreach ($Skill in $Skills) {
    $SkillFile = Join-Path $Skill.FullName 'SKILL.md'
    if (-not (Test-Path -LiteralPath $SkillFile -PathType Leaf)) {
        $Failures.Add("Нет SKILL.md: $($Skill.Name)")
        continue
    }
    $Text = Get-Content -LiteralPath $SkillFile -Raw -Encoding UTF8
    if ($Text -notmatch '(?s)^---\s*.*?name:\s*[^\r\n]+.*?description:\s*[^\r\n]+.*?---') {
        $Failures.Add("Некорректный front matter: $($Skill.Name)")
    }
}

if ($Failures.Count -gt 0) {
    foreach ($Failure in $Failures) { Write-Error $Failure }
    exit 1
}

Write-Host "Проверки пройдены: профилей $($Profiles.Count), skills $($Skills.Count)."
