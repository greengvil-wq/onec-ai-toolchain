[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Repository,
    [Parameter(Mandatory = $true)][string]$TaskDirectory,
    [string[]]$ExpectedTest = @(),
    [string]$CoverageJustification = '',
    [string]$JUnit = '',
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
$baseline = Join-Path $TaskDirectory 'baseline.json'
$plan = Join-Path $TaskDirectory 'change-plan.json'
if (-not (Test-Path -LiteralPath $baseline -PathType Leaf)) {
    throw "Task baseline is missing: $baseline"
}

$arguments = @(
    $runtime, 'evaluate',
    '--baseline', $baseline,
    '--repository', $repositoryPath,
    '--output', $plan
)
foreach ($name in $ExpectedTest) { $arguments += @('--expected-test', $name) }
if ($CoverageJustification) { $arguments += @('--coverage-justification', $CoverageJustification) }
& $Python @PythonArguments @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($JUnit) {
    $verification = Join-Path $TaskDirectory 'junit-verification.json'
    & $Python @PythonArguments $runtime verify-junit `
        --plan $plan `
        --junit $JUnit `
        --output $verification
    exit $LASTEXITCODE
}

Write-Host "Change plan: $plan"
