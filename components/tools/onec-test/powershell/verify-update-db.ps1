[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$DesignerExe,
    [ValidateSet("File", "Server")] [string]$InfobaseKind = "File",
    [Parameter(Mandatory = $true)] [string]$Infobase,
    [string]$UserName = "",
    [string]$Password = "",
    [Parameter(Mandatory = $true)] [string]$OutputDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "journal-evidence.ps1")

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$logPath = Join-Path $OutputDirectory "update-db.log"
$registrationLogPath = if ($InfobaseKind -eq "File") { Join-Path $Infobase "1Cv8Log" } else { $null }
$technologicalLogPath = Join-Path $env:LOCALAPPDATA "1C\1cv8\logs"
$registrationBefore = @(Get-1CJournalSnapshot $registrationLogPath)
$technologicalBefore = @(Get-1CJournalSnapshot $technologicalLogPath)
$startedAt = Get-Date

$connectionKey = if ($InfobaseKind -eq "File") { "/F" } else { "/S" }
$arguments = @("DESIGNER", $connectionKey, "`"$Infobase`"")
if ($UserName) { $arguments += "/N`"$UserName`"" }
if ($Password) { $arguments += "/P`"$Password`"" }
$arguments += "/UpdateDBCfg", "/Out", "`"$logPath`"", "/DisableStartupDialogs"
$process = Start-Process -FilePath $DesignerExe -ArgumentList $arguments -Wait -PassThru

$journalEvidence = Write-1CJournalEvidence -RegistrationLogPath $registrationLogPath `
    -TechnologicalLogPath $technologicalLogPath -RegistrationBefore $registrationBefore `
    -TechnologicalBefore $technologicalBefore -StartedAt $startedAt `
    -OutputPath (Join-Path $OutputDirectory "journal-evidence.json")
$log = if (Test-Path -LiteralPath $logPath) { Get-Content -LiteralPath $logPath -Raw } else { "" }
if ($log) { Write-Host $log }
if ($process.ExitCode -ne 0) {
    Write-Error "UpdateDBCfg failed with exit code $($process.ExitCode)."
    exit $process.ExitCode
}
foreach ($pattern in @("При проверке метаданных обнаружены ошибки", "Операция не может быть выполнена")) {
    if ($log -match [regex]::Escape($pattern)) {
        Write-Error "UpdateDBCfg log contains a failure marker: $pattern"
        exit 1
    }
}

Write-Host "Database configuration update passed."
Write-Host "Registration-log files changed: $(@($journalEvidence.registrationLog.changedFiles).Count)"
Write-Host "Technological-log files changed: $(@($journalEvidence.technologicalLog.changedFiles).Count)"
exit 0
