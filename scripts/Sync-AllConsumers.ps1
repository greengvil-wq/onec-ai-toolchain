[CmdletBinding()]
param(
    [string]$Registry = (Join-Path (Split-Path -Parent $PSScriptRoot) 'consumers/registry.local.json'),
    [switch]$DryRun,
    [switch]$Force,
    [switch]$Prune
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $Registry -PathType Leaf)) {
    throw "Локальный реестр consumer-проектов не найден: $Registry"
}

$Consumers = Get-Content -LiteralPath $Registry -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($Consumer in @($Consumers)) {
    Write-Host "=== $($Consumer.name) ==="
    & (Join-Path $PSScriptRoot 'Sync-Toolchain.ps1') `
        -TargetRepo ([string]$Consumer.path) `
        -Profile ([string]$Consumer.profile) `
        -DryRun:$DryRun `
        -Force:$Force `
        -Prune:$Prune
}
