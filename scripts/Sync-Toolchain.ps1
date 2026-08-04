[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)]
    [string]$TargetRepo,

    [Parameter(Mandatory)]
    [string]$Profile,

    [switch]$DryRun,
    [switch]$Force,
    [switch]$Prune
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ToolchainRoot = [System.IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$TargetRoot = [System.IO.Path]::GetFullPath($TargetRepo)
$ProfilePath = Join-Path $ToolchainRoot "profiles/$Profile.json"
$LockDir = Join-Path $TargetRoot '.toolchain'
$LockPath = Join-Path $LockDir 'toolchain.lock.json'

function Get-FileHashHex {
    param([Parameter(Mandatory)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Add-DirectorySeparator {
    param([Parameter(Mandatory)][string]$Path)

    $Full = [System.IO.Path]::GetFullPath($Path)
    $Separator = [string][System.IO.Path]::DirectorySeparatorChar
    $Alternate = [string][System.IO.Path]::AltDirectorySeparatorChar

    if (-not $Full.EndsWith($Separator) -and -not $Full.EndsWith($Alternate)) {
        $Full += $Separator
    }

    return $Full
}

function Test-IsWithinRoot {
    param(
        [Parameter(Mandatory)][string]$Root,
        [Parameter(Mandatory)][string]$Candidate
    )

    $RootWithSeparator = Add-DirectorySeparator -Path $Root
    $CandidateFull = [System.IO.Path]::GetFullPath($Candidate)

    return $CandidateFull.StartsWith(
        $RootWithSeparator,
        [System.StringComparison]::OrdinalIgnoreCase
    )
}

function Get-RelativeNormalizedPath {
    param(
        [Parameter(Mandatory)][string]$Base,
        [Parameter(Mandatory)][string]$Path
    )

    $BaseUri = New-Object System.Uri((Add-DirectorySeparator -Path $Base))
    $PathUri = New-Object System.Uri([System.IO.Path]::GetFullPath($Path))
    $RelativeUri = $BaseUri.MakeRelativeUri($PathUri)

    return [System.Uri]::UnescapeDataString($RelativeUri.ToString()).Replace('\', '/')
}

function Resolve-ProfileEntries {
    param(
        [Parameter(Mandatory)][string]$Name,
        [string[]]$Stack = @()
    )

    if ($Stack -contains $Name) {
        throw "Profile inheritance cycle: $($Stack -join ' -> ') -> $Name"
    }

    $Path = Join-Path $ToolchainRoot "profiles/$Name.json"
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Profile not found: $Path"
    }

    $Data = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    $Entries = @()

    if (($Data.PSObject.Properties.Name -contains 'extends') -and $Data.extends) {
        $Entries += Resolve-ProfileEntries `
            -Name ([string]$Data.extends) `
            -Stack ($Stack + $Name)
    }

    $Entries += @($Data.entries)
    return $Entries
}

function Get-ToolchainRepository {
    $Fallback = 'greengvil-wq/onec-ai-toolchain'

    try {
        $Origin = (& git -C $ToolchainRoot remote get-url origin 2>$null).Trim()
        if ($Origin -match 'github\.com[:/](?<repo>[^/]+/[^/.]+)(?:\.git)?$') {
            return [string]$Matches.repo
        }
    }
    catch {
        # Use the fallback when Git or origin is unavailable.
    }

    return $Fallback
}

if (-not (Test-Path -LiteralPath $TargetRoot -PathType Container)) {
    throw "Target repository not found: $TargetRoot"
}

if (-not (Test-Path -LiteralPath $ProfilePath -PathType Leaf)) {
    throw "Profile not found: $ProfilePath"
}

$PreviousLock = $null
$PreviousByPath = @{}

if (Test-Path -LiteralPath $LockPath -PathType Leaf) {
    $PreviousLock = Get-Content -LiteralPath $LockPath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($Item in @($PreviousLock.files)) {
        $PreviousByPath[[string]$Item.path] = [string]$Item.sha256
    }
}

$Entries = Resolve-ProfileEntries -Name $Profile
$Planned = New-Object 'System.Collections.Generic.List[object]'

foreach ($Entry in $Entries) {
    $Source = [System.IO.Path]::GetFullPath((Join-Path $ToolchainRoot ([string]$Entry.source)))
    $Target = [System.IO.Path]::GetFullPath((Join-Path $TargetRoot ([string]$Entry.target)))

    if (-not (Test-IsWithinRoot -Root $ToolchainRoot -Candidate $Source)) {
        throw "Source is outside the toolchain root: $Source"
    }

    if (-not (Test-IsWithinRoot -Root $TargetRoot -Candidate $Target)) {
        throw "Target is outside the consumer repository: $Target"
    }

    if (-not (Test-Path -LiteralPath $Source)) {
        throw "Profile source not found: $Source"
    }

    if (Test-Path -LiteralPath $Source -PathType Container) {
        $Files = Get-ChildItem -LiteralPath $Source -File -Recurse
        foreach ($File in $Files) {
            $RelInside = Get-RelativeNormalizedPath -Base $Source -Path $File.FullName
            $Destination = Join-Path $Target $RelInside
            $RelTarget = Get-RelativeNormalizedPath -Base $TargetRoot -Path $Destination

            $Planned.Add([pscustomobject]@{
                Source = $File.FullName
                Destination = $Destination
                Relative = $RelTarget
            })
        }
    }
    else {
        $RelTarget = Get-RelativeNormalizedPath -Base $TargetRoot -Path $Target
        $Planned.Add([pscustomobject]@{
            Source = $Source
            Destination = $Target
            Relative = $RelTarget
        })
    }
}

# The final profile entry for a target path wins.
$PlannedByPath = @{}
foreach ($Item in $Planned) {
    $PlannedByPath[$Item.Relative] = $Item
}
$Planned = @($PlannedByPath.Values | Sort-Object Relative)

foreach ($Item in $Planned) {
    if (Test-Path -LiteralPath $Item.Destination -PathType Leaf) {
        $CurrentHash = Get-FileHashHex -Path $Item.Destination

        if ($PreviousByPath.ContainsKey($Item.Relative)) {
            $ExpectedHash = $PreviousByPath[$Item.Relative]
            if (($CurrentHash -ne $ExpectedHash) -and (-not $Force)) {
                throw "Synchronized file was changed locally: '$($Item.Relative)'. Move the change to the toolchain or use -Force after review."
            }
        }
        elseif (-not $Force) {
            throw "Target file already exists but is absent from the previous lock file: '$($Item.Relative)'. Use -Force only after review."
        }
    }
}

$Removed = @()
if ($Prune -and $PreviousLock) {
    $CurrentPaths = @($Planned | ForEach-Object Relative)

    foreach ($Old in @($PreviousLock.files)) {
        $OldPath = [string]$Old.path
        if ($CurrentPaths -notcontains $OldPath) {
            $AbsoluteOld = Join-Path $TargetRoot $OldPath

            if (Test-Path -LiteralPath $AbsoluteOld -PathType Leaf) {
                $CurrentHash = Get-FileHashHex -Path $AbsoluteOld
                if (($CurrentHash -ne [string]$Old.sha256) -and (-not $Force)) {
                    throw "Cannot remove a stale file changed locally: '$OldPath'."
                }
                $Removed += $AbsoluteOld
            }
        }
    }
}

if ($DryRun) {
    Write-Host "Profile: $Profile"
    Write-Host "Target: $TargetRoot"
    Write-Host "Files to synchronize: $($Planned.Count)"

    foreach ($Item in $Planned) {
        Write-Host "  COPY $($Item.Relative)"
    }

    foreach ($Item in $Removed) {
        Write-Host "  DELETE $(Get-RelativeNormalizedPath -Base $TargetRoot -Path $Item)"
    }

    exit 0
}

foreach ($Item in $Planned) {
    $Parent = Split-Path -Parent $Item.Destination
    if (-not (Test-Path -LiteralPath $Parent)) {
        New-Item -ItemType Directory -Path $Parent -Force | Out-Null
    }

    Copy-Item -LiteralPath $Item.Source -Destination $Item.Destination -Force
}

foreach ($Item in $Removed) {
    Remove-Item -LiteralPath $Item -Force
}

if (-not (Test-Path -LiteralPath $LockDir)) {
    New-Item -ItemType Directory -Path $LockDir -Force | Out-Null
}

$GitSha = $null
try {
    $GitSha = (& git -C $ToolchainRoot rev-parse HEAD 2>$null).Trim()
}
catch {
    $GitSha = $null
}

$ProfileData = Get-Content -LiteralPath $ProfilePath -Raw -Encoding UTF8 | ConvertFrom-Json
$LockFiles = foreach ($Item in $Planned) {
    [ordered]@{
        path = $Item.Relative
        sha256 = Get-FileHashHex -Path $Item.Destination
    }
}

$Lock = [ordered]@{
    schemaVersion = 1
    toolchain = Get-ToolchainRepository
    sourceSha = $GitSha
    profile = $Profile
    profileVersion = [int]$ProfileData.version
    generatedAtUtc = [DateTime]::UtcNow.ToString('o')
    files = @($LockFiles)
}

$Json = $Lock | ConvertTo-Json -Depth 10
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($LockPath, $Json, $Utf8NoBom)

Write-Host "Synchronization completed. Lock file: $LockPath"
