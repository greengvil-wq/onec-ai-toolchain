[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Failures = New-Object 'System.Collections.Generic.List[string]'

$ProfilesPath = Join-Path $Root 'profiles'
$SkillsPath = Join-Path $Root 'components/skills'

if (-not (Test-Path -LiteralPath $ProfilesPath -PathType Container)) {
    throw "Profiles directory not found: $ProfilesPath"
}

if (-not (Test-Path -LiteralPath $SkillsPath -PathType Container)) {
    throw "Skills directory not found: $SkillsPath"
}

$Profiles = @(Get-ChildItem -LiteralPath $ProfilesPath -Filter '*.json' -File)
$ProfileNames = @{}

foreach ($ProfileFile in $Profiles) {
    try {
        $Profile = Get-Content -LiteralPath $ProfileFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json

        if (-not $Profile.name) {
            $Failures.Add("Missing name: $($ProfileFile.Name)")
        }
        else {
            $ProfileNames[[string]$Profile.name] = $true
        }

        if (-not $Profile.version) {
            $Failures.Add("Missing version: $($ProfileFile.Name)")
        }

        foreach ($Entry in @($Profile.entries)) {
            $SourceValue = [string]$Entry.source
            $TargetValue = [string]$Entry.target
            $Source = Join-Path $Root $SourceValue

            if (-not (Test-Path -LiteralPath $Source)) {
                $Failures.Add("Source not found '$SourceValue' in $($ProfileFile.Name)")
            }

            if ([System.IO.Path]::IsPathRooted($SourceValue) -or
                [System.IO.Path]::IsPathRooted($TargetValue)) {
                $Failures.Add("Absolute path in $($ProfileFile.Name): $SourceValue -> $TargetValue")
            }
        }
    }
    catch {
        $Failures.Add("Invalid JSON $($ProfileFile.Name): $($_.Exception.Message)")
    }
}

foreach ($ProfileFile in $Profiles) {
    try {
        $Profile = Get-Content -LiteralPath $ProfileFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if (($Profile.PSObject.Properties.Name -contains 'extends') -and $Profile.extends) {
            if (-not $ProfileNames.ContainsKey([string]$Profile.extends)) {
                $Failures.Add("Base profile not found '$($Profile.extends)' in $($ProfileFile.Name)")
            }
        }
    }
    catch {
        # JSON errors are reported above.
    }
}

$Skills = @(Get-ChildItem -LiteralPath $SkillsPath -Directory)
foreach ($Skill in $Skills) {
    $SkillFile = Join-Path $Skill.FullName 'SKILL.md'

    if (-not (Test-Path -LiteralPath $SkillFile -PathType Leaf)) {
        $Failures.Add("Missing SKILL.md: $($Skill.Name)")
        continue
    }

    $Text = Get-Content -LiteralPath $SkillFile -Raw -Encoding UTF8
    if ($Text -notmatch '(?s)^---\s*.*?name:\s*[^\r\n]+.*?description:\s*[^\r\n]+.*?---') {
        $Failures.Add("Invalid front matter: $($Skill.Name)")
    }
}

if ($Failures.Count -gt 0) {
    foreach ($Failure in $Failures) {
        Write-Error $Failure
    }
    exit 1
}

Write-Host "Checks passed: profiles $($Profiles.Count), skills $($Skills.Count)."
