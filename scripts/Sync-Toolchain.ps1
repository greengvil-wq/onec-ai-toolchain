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

$ToolchainRoot = Split-Path -Parent $PSScriptRoot
$TargetRoot = [System.IO.Path]::GetFullPath($TargetRepo)
$ProfilePath = Join-Path $ToolchainRoot "profiles/$Profile.json"
$LockDir = Join-Path $TargetRoot '.toolchain'
$LockPath = Join-Path $LockDir 'toolchain.lock.json'

function Get-FileHashHex {
    param([Parameter(Mandatory)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-RelativeNormalizedPath {
    param([Parameter(Mandatory)][string]$Base, [Parameter(Mandatory)][string]$Path)
    return [System.IO.Path]::GetRelativePath($Base, $Path).Replace('\\', '/')
}

function Resolve-ProfileEntries {
    param([Parameter(Mandatory)][string]$Name, [string[]]$Stack = @())

    if ($Stack -contains $Name) {
        throw "Обнаружен цикл наследования профилей: $($Stack -join ' -> ') -> $Name"
    }

    $Path = Join-Path $ToolchainRoot "profiles/$Name.json"
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Профиль не найден: $Path"
    }

    $Data = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    $Entries = @()
    if ($Data.PSObject.Properties.Name -contains 'extends' -and $Data.extends) {
        $Entries += Resolve-ProfileEntries -Name ([string]$Data.extends) -Stack ($Stack + $Name)
    }
    $Entries += @($Data.entries)
    return $Entries
}

if (-not (Test-Path -LiteralPath $TargetRoot -PathType Container)) {
    throw "Целевой репозиторий не найден: $TargetRoot"
}
if (-not (Test-Path -LiteralPath $ProfilePath -PathType Leaf)) {
    throw "Профиль не найден: $ProfilePath"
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
$Planned = [System.Collections.Generic.List[object]]::new()

foreach ($Entry in $Entries) {
    $Source = [System.IO.Path]::GetFullPath((Join-Path $ToolchainRoot ([string]$Entry.source)))
    $Target = [System.IO.Path]::GetFullPath((Join-Path $TargetRoot ([string]$Entry.target)))

    if (-not $Source.StartsWith([System.IO.Path]::GetFullPath($ToolchainRoot), [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Source выходит за пределы toolchain: $Source"
    }
    if (-not $Target.StartsWith($TargetRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Target выходит за пределы consumer-проекта: $Target"
    }
    if (-not (Test-Path -LiteralPath $Source)) {
        throw "Источник профиля не найден: $Source"
    }

    if (Test-Path -LiteralPath $Source -PathType Container) {
        $Files = Get-ChildItem -LiteralPath $Source -File -Recurse
        foreach ($File in $Files) {
            $RelInside = [System.IO.Path]::GetRelativePath($Source, $File.FullName)
            $Destination = Join-Path $Target $RelInside
            $RelTarget = Get-RelativeNormalizedPath -Base $TargetRoot -Path $Destination
            $Planned.Add([pscustomobject]@{ Source = $File.FullName; Destination = $Destination; Relative = $RelTarget })
        }
    }
    else {
        $RelTarget = Get-RelativeNormalizedPath -Base $TargetRoot -Path $Target
        $Planned.Add([pscustomobject]@{ Source = $Source; Destination = $Target; Relative = $RelTarget })
    }
}

# Последняя запись профиля для одного target имеет приоритет.
$PlannedByPath = @{}
foreach ($Item in $Planned) { $PlannedByPath[$Item.Relative] = $Item }
$Planned = @($PlannedByPath.Values | Sort-Object Relative)

foreach ($Item in $Planned) {
    if (Test-Path -LiteralPath $Item.Destination -PathType Leaf) {
        $CurrentHash = Get-FileHashHex -Path $Item.Destination
        if ($PreviousByPath.ContainsKey($Item.Relative)) {
            $ExpectedHash = $PreviousByPath[$Item.Relative]
            if ($CurrentHash -ne $ExpectedHash -and -not $Force) {
                throw "Локально изменён синхронизированный файл '$($Item.Relative)'. Перенесите изменение в toolchain или используйте -Force."
            }
        }
        elseif (-not $Force) {
            throw "Файл '$($Item.Relative)' уже существует, но отсутствует в предыдущем lock-файле. Используйте -Force только после проверки."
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
                if ($CurrentHash -ne [string]$Old.sha256 -and -not $Force) {
                    throw "Нельзя удалить локально изменённый устаревший файл '$OldPath'."
                }
                $Removed += $AbsoluteOld
            }
        }
    }
}

if ($DryRun) {
    Write-Host "Профиль: $Profile"
    Write-Host "Цель: $TargetRoot"
    Write-Host "Файлов к синхронизации: $($Planned.Count)"
    foreach ($Item in $Planned) { Write-Host "  COPY $($Item.Relative)" }
    foreach ($Item in $Removed) { Write-Host "  DELETE $(Get-RelativeNormalizedPath -Base $TargetRoot -Path $Item)" }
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
catch { $GitSha = $null }

$ProfileData = Get-Content -LiteralPath $ProfilePath -Raw -Encoding UTF8 | ConvertFrom-Json
$LockFiles = foreach ($Item in $Planned) {
    [ordered]@{
        path = $Item.Relative
        sha256 = Get-FileHashHex -Path $Item.Destination
    }
}

$Lock = [ordered]@{
    schemaVersion = 1
    toolchain = 'greengvil-wq/onec-ai-toolchain'
    sourceSha = $GitSha
    profile = $Profile
    profileVersion = [int]$ProfileData.version
    generatedAtUtc = [DateTime]::UtcNow.ToString('o')
    files = @($LockFiles)
}

$Lock | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $LockPath -Encoding UTF8
Write-Host "Синхронизация завершена. Lock: $LockPath"
