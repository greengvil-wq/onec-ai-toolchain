[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$EnterpriseExe,
    [ValidateSet('File', 'Server')][string]$InfobaseKind = 'Server',
    [Parameter(Mandatory = $true)][string]$Infobase,
    [Parameter(Mandatory = $true)][string]$CredentialFile,
    [Parameter(Mandatory = $true)][string]$TestExtension,
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [string]$ProjectPath = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Quote-ProcessArgument {
    param([string]$Value)
    return '"' + $Value.Replace('"', '\"') + '"'
}

$enterprise = (Resolve-Path -LiteralPath $EnterpriseExe).Path
$credential = Import-Clixml -LiteralPath $CredentialFile
if ($credential -isnot [System.Management.Automation.PSCredential]) {
    throw "Credential file does not contain PSCredential: $CredentialFile"
}
$password = $credential.GetNetworkCredential().Password
$null = New-Item -ItemType Directory -Path $OutputDirectory -Force
$output = (Resolve-Path -LiteralPath $OutputDirectory).Path
$junit = Join-Path $output 'junit.xml'
$log = Join-Path $output 'yaxunit.log'
$clientLog = Join-Path $output 'client.log'
$configPath = Join-Path $output 'yaxunit.json'
$resultPath = Join-Path $output 'run-result.json'

$config = [ordered]@{
    reportPath = $junit
    closeAfterTests = $true
    filter = [ordered]@{ extensions = @($TestExtension) }
    settings = [ordered]@{ ВТранзакции = $false }
    reportFormat = 'jUnit'
    reports = @()
    showReport = $false
    logging = [ordered]@{ file = $log; console = $true; enable = $true; level = 'info' }
    exitCode = ''
    projectPath = $ProjectPath
    workspacePath = ''
    ДымовыеТесты = $false
    rpc = [ordered]@{ port = 0; enable = $false; key = ''; transport = 'ws' }
    ПодключатьВнешниеКомпоненты = $true
}
[IO.File]::WriteAllText($configPath, ($config | ConvertTo-Json -Depth 10), [Text.UTF8Encoding]::new($false))

$connectionKey = if ($InfobaseKind -eq 'File') { '/F' } else { '/S' }
$arguments = @(
    'ENTERPRISE', $connectionKey, (Quote-ProcessArgument $Infobase),
    ('/N' + (Quote-ProcessArgument $credential.UserName)),
    ('/P' + (Quote-ProcessArgument $password)),
    '/DisableStartupMessages', '/DisableStartupDialogs',
    '/Out', (Quote-ProcessArgument $clientLog),
    '/C', (Quote-ProcessArgument "RunUnitTests=$configPath")
)
$started = Get-Date
$process = Start-Process -FilePath $enterprise -ArgumentList ($arguments -join ' ') -Wait -PassThru
$duration = (Get-Date) - $started
if ($process.ExitCode -ne 0) { throw "1C client exited with code $($process.ExitCode)." }
if (-not (Test-Path -LiteralPath $junit -PathType Leaf)) { throw "JUnit was not created: $junit" }

[xml]$document = [IO.File]::ReadAllText($junit, [Text.Encoding]::UTF8)
$suites = @($document.SelectNodes('//testsuite'))
$cases = @($document.SelectNodes('//testcase'))
if ($suites.Count -eq 0 -or $cases.Count -eq 0) { throw 'JUnit does not contain executed tests.' }
$errors = ($suites | ForEach-Object { [int]$_.errors } | Measure-Object -Sum).Sum
$failures = ($suites | ForEach-Object { [int]$_.failures } | Measure-Object -Sum).Sum
$skipped = ($suites | ForEach-Object { [int]$_.skipped } | Measure-Object -Sum).Sum
$passed = $errors -eq 0 -and $failures -eq 0 -and $skipped -eq 0
$result = [ordered]@{
    passed = $passed
    startedAt = $started.ToString('o')
    durationMilliseconds = [math]::Round($duration.TotalMilliseconds)
    clientExitCode = $process.ExitCode
    testCount = $cases.Count
    errorCount = $errors
    failureCount = $failures
    skippedCount = $skipped
    junit = $junit
    log = $log
}
[IO.File]::WriteAllText($resultPath, ($result | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
if (-not $passed) { throw "YAxUnit failed: errors=$errors failures=$failures skipped=$skipped" }
Write-Host "YAxUnit passed: $($cases.Count) tests. JUnit: $junit"
