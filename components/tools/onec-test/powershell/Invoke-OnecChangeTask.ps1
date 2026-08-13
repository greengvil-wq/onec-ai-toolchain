[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Repository,
    [Parameter(Mandatory = $true)][string]$TaskDirectory,
    [Parameter(Mandatory = $true)][string]$DesignerExe,
    [Parameter(Mandatory = $true)][string]$EnterpriseExe,
    [ValidateSet('File', 'Server')][string]$InfobaseKind = 'Server',
    [Parameter(Mandatory = $true)][string]$Infobase,
    [Parameter(Mandatory = $true)][string]$CredentialFile,
    [Parameter(Mandatory = $true)][string]$TestExtensionDirectory,
    [Parameter(Mandatory = $true)][string]$TestExtensionName,
    [string[]]$ExpectedTest = @(),
    [string]$CoverageJustification = '',
    [switch]$SkipApplicationLoad
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repositoryPath = (Resolve-Path -LiteralPath $Repository).Path
$taskPath = (Resolve-Path -LiteralPath $TaskDirectory).Path
$credential = Import-Clixml -LiteralPath $CredentialFile
if ($credential -isnot [System.Management.Automation.PSCredential]) { throw 'Invalid credential file.' }
$password = $credential.GetNetworkCredential().Password

$testArguments = @{
    Repository = $repositoryPath
    TaskDirectory = $taskPath
    ExpectedTest = $ExpectedTest
    CoverageJustification = $CoverageJustification
}
& (Join-Path $PSScriptRoot 'Test-OnecChangeTask.ps1') @testArguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$planPath = Join-Path $taskPath 'change-plan.json'
$plan = [IO.File]::ReadAllText($planPath, [Text.Encoding]::UTF8) | ConvertFrom-Json

if (-not $SkipApplicationLoad -and @($plan.applicationFiles).Count -gt 0) {
    $relativeFiles = @($plan.applicationFiles | ForEach-Object { $_.Substring('src/cf/'.Length) })
    & (Join-Path $PSScriptRoot 'verify-partial-load.ps1') `
        -DesignerExe $DesignerExe -InfobaseKind $InfobaseKind -Infobase $Infobase `
        -ConfigDir (Join-Path $repositoryPath 'src/cf') -Files ($relativeFiles -join ',') `
        -UserName $credential.UserName -Password $password `
        -OutputDirectory (Join-Path $taskPath 'application-load')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & (Join-Path $PSScriptRoot 'verify-update-db.ps1') `
        -DesignerExe $DesignerExe -InfobaseKind $InfobaseKind -Infobase $Infobase `
        -UserName $credential.UserName -Password $password `
        -OutputDirectory (Join-Path $taskPath 'application-update')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$extensionLog = Join-Path $taskPath 'test-extension-load.log'
$connectionKey = if ($InfobaseKind -eq 'File') { '/F' } else { '/S' }
$designerArguments = @('DESIGNER', $connectionKey, "`"$Infobase`"", "/N`"$($credential.UserName)`"")
if ($password) { $designerArguments += "/P`"$password`"" }
$designerArguments += @(
    '/LoadConfigFromFiles', "`"$TestExtensionDirectory`"", '-Extension', "`"$TestExtensionName`"",
    '-Format', 'Hierarchical', '/Out', "`"$extensionLog`"", '/DisableStartupDialogs'
)
$load = Start-Process -FilePath $DesignerExe -ArgumentList $designerArguments -Wait -PassThru
if ($load.ExitCode -ne 0) { throw "Test extension load failed with code $($load.ExitCode)." }
$updateLog = Join-Path $taskPath 'test-extension-update.log'
$updateArguments = @('DESIGNER', $connectionKey, "`"$Infobase`"", "/N`"$($credential.UserName)`"")
if ($password) { $updateArguments += "/P`"$password`"" }
$updateArguments += @('/UpdateDBCfg', '-Extension', "`"$TestExtensionName`"", '/Out', "`"$updateLog`"", '/DisableStartupDialogs')
$update = Start-Process -FilePath $DesignerExe -ArgumentList $updateArguments -Wait -PassThru
if ($update.ExitCode -ne 0) { throw "Test extension update failed with code $($update.ExitCode)." }

$runDirectory = Join-Path $taskPath 'yaxunit-full'
& (Join-Path $PSScriptRoot 'Invoke-YAxUnit.ps1') `
    -EnterpriseExe $EnterpriseExe -InfobaseKind $InfobaseKind -Infobase $Infobase `
    -CredentialFile $CredentialFile -TestExtension $TestExtensionName `
    -OutputDirectory $runDirectory -ProjectPath $repositoryPath
$junit = Join-Path $runDirectory 'junit.xml'
& (Join-Path $PSScriptRoot 'Test-OnecChangeTask.ps1') @testArguments -JUnit $junit
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Change task passed: new tests are present in JUnit and full regression is green."
