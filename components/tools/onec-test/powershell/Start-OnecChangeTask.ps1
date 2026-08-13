[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Repository,
    [Parameter(Mandatory = $true)][string]$TaskDirectory,
    [string]$GuardRuntime = '',
    [string]$Python = 'py',
    [string[]]$PythonArguments = @('-3')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repositoryPath = (Resolve-Path -LiteralPath $Repository).Path
if (-not $GuardRuntime) {
    $candidates = @(
        (Join-Path $PSScriptRoot '..\onec_change_guard.py'),
        (Join-Path $PSScriptRoot '..\runtime\onec_change_guard.py')
    )
    $GuardRuntime = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $GuardRuntime) { throw 'onec_change_guard.py was not found.' }
$runtime = (Resolve-Path -LiteralPath $GuardRuntime).Path
$null = New-Item -ItemType Directory -Path $TaskDirectory -Force
$baseline = Join-Path $TaskDirectory 'baseline.json'

& $Python @PythonArguments $runtime snapshot `
    --repository $repositoryPath `
    --output $baseline
if ($LASTEXITCODE -ne 0) { throw "Cannot create task baseline: exit $LASTEXITCODE" }

Write-Host "Task baseline: $baseline"
