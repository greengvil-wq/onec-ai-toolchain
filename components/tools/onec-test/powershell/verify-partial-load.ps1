[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$DesignerExe,
    [ValidateSet("File", "Server")] [string]$InfobaseKind = "File",
    [Parameter(Mandatory = $true)] [string]$Infobase,
    [Parameter(Mandatory = $true)] [string]$ConfigDir,
    [Parameter(Mandatory = $true)] [string]$Files,
    [string]$UserName = "",
    [string]$Password = "",
    [Parameter(Mandatory = $true)] [string]$OutputDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "journal-evidence.ps1")

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$listFile = Join-Path $OutputDirectory "partial-load-files.txt"
$logPath = Join-Path $OutputDirectory "partial-load.log"
$dumpInfo = Join-Path $ConfigDir "ConfigDumpInfo.xml"
$backup = Join-Path $env:TEMP ("ConfigDumpInfo.{0}.xml" -f [guid]::NewGuid().ToString("N"))
$hadDumpInfo = Test-Path -LiteralPath $dumpInfo -PathType Leaf
$beforeHash = if ($hadDumpInfo) { (Get-FileHash -LiteralPath $dumpInfo -Algorithm SHA256).Hash } else { $null }
$fileList = @($Files -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($fileList.Count -eq 0) { throw "At least one partial-load file is required." }
[System.IO.File]::WriteAllLines($listFile, $fileList, [System.Text.UTF8Encoding]::new($true))

$registrationLogPath = if ($InfobaseKind -eq "File") { Join-Path $Infobase "1Cv8Log" } else { $null }
$technologicalLogPath = Join-Path $env:LOCALAPPDATA "1C\1cv8\logs"
$registrationBefore = @(Get-1CJournalSnapshot $registrationLogPath)
$technologicalBefore = @(Get-1CJournalSnapshot $technologicalLogPath)
$startedAt = Get-Date

if ($hadDumpInfo) { Copy-Item -LiteralPath $dumpInfo -Destination $backup -Force }
$exitCode = 1
try {
    $connectionKey = if ($InfobaseKind -eq "File") { "/F" } else { "/S" }
    $arguments = @(
        "DESIGNER", $connectionKey, "`"$Infobase`""
    )
    if ($UserName) { $arguments += "/N`"$UserName`"" }
    if ($Password) { $arguments += "/P`"$Password`"" }
    $arguments += @(
        "/LoadConfigFromFiles", "`"$ConfigDir`"",
        "-listFile", "`"$listFile`"", "-partial", "-updateConfigDumpInfo",
        "-Format", "Hierarchical", "/Out", "`"$logPath`"", "/DisableStartupDialogs"
    )
    $process = Start-Process -FilePath $DesignerExe -ArgumentList $arguments -Wait -PassThru
    $exitCode = $process.ExitCode
}
finally {
    if ($hadDumpInfo) {
        Copy-Item -LiteralPath $backup -Destination $dumpInfo -Force
        Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
        if ((Get-FileHash -LiteralPath $dumpInfo -Algorithm SHA256).Hash -ne $beforeHash) {
            throw "ConfigDumpInfo.xml was not restored byte-for-byte."
        }
    } elseif (Test-Path -LiteralPath $dumpInfo) {
        Remove-Item -LiteralPath $dumpInfo -Force
    }
}

$journalEvidence = Write-1CJournalEvidence -RegistrationLogPath $registrationLogPath `
    -TechnologicalLogPath $technologicalLogPath -RegistrationBefore $registrationBefore `
    -TechnologicalBefore $technologicalBefore -StartedAt $startedAt `
    -OutputPath (Join-Path $OutputDirectory "journal-evidence.json")
$log = if (Test-Path -LiteralPath $logPath) { Get-Content -LiteralPath $logPath -Raw } else { "" }
if ($log) { Write-Host $log }
if ($exitCode -ne 0) { Write-Error "Partial load failed with exit code $exitCode."; exit $exitCode }

$fatalPatterns = @(
    "Неверное свойство объекта метаданных", "не входит в состав объекта метаданных",
    "Неизвестное имя типа", "Неизвестный объект метаданных",
    "Ни один из документов не является регистратором для регистра",
    "Неверное значение перечисления", "не может быть приведен к типу",
    "Значение контролируемого свойства", "Режим совместимости расширения",
    "Переопределение свойств", "При проверке метаданных обнаружены ошибки",
    "Операция не может быть выполнена"
)
foreach ($pattern in $fatalPatterns) {
    if ($log -match [regex]::Escape($pattern)) {
        Write-Error "Partial-load log contains a failure marker: $pattern"
        exit 1
    }
}

Write-Host "Partial XML load passed; ConfigDumpInfo.xml was preserved."
Write-Host "Registration-log files changed: $(@($journalEvidence.registrationLog.changedFiles).Count)"
Write-Host "Technological-log files changed: $(@($journalEvidence.technologicalLog.changedFiles).Count)"
exit 0
