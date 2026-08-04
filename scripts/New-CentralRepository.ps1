[CmdletBinding()]
param(
    [string]$Repository = 'greengvil-wq/onec-ai-toolchain',
    [ValidateSet('private','public','internal')]
    [string]$Visibility = 'private'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
    throw 'GitHub CLI (gh) не найден. Установите его и выполните gh auth login.'
}

$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Root '.git'))) {
    & git -C $Root init -b main
}

& gh repo create $Repository --$Visibility --source $Root --remote origin
Write-Host "Репозиторий создан. Для первой публикации отдельно выполните проверку, commit и push."
