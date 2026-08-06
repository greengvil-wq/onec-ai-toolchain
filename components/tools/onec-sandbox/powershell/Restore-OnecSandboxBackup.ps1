[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$DatabaseId,
    [Parameter(Mandatory = $true)][string]$ConnectionString,
    [ValidateSet('Server', 'File')][string]$ConnectionType = 'Server',
    [Parameter(Mandatory = $true)][string]$OnecExecutable,
    [Parameter(Mandatory = $true)][string]$ManifestPath,
    [Parameter(Mandatory = $true)][string]$Confirmation,
    [string]$UserName = '',
    [string]$Password = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Confirmation -cne "RESTORE:$DatabaseId") {
    throw "Confirmation must be exactly RESTORE:$DatabaseId"
}
$manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.schemaVersion -ne 1 -or $manifest.database -ne $DatabaseId -or $manifest.verified -ne $true) {
    throw 'Backup manifest does not authorize this restore'
}
$backupPath = [string]$manifest.backupPath
if (-not (Test-Path -LiteralPath $backupPath -PathType Leaf)) { throw 'Backup file does not exist' }
$backup = Get-Item -LiteralPath $backupPath
$hash = (Get-FileHash -LiteralPath $backupPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($backup.Length -ne [long]$manifest.sizeBytes -or $hash -ne [string]$manifest.sha256) {
    throw 'Backup integrity validation failed'
}
$logPath = [System.IO.Path]::ChangeExtension($ManifestPath, '.restore.log')
$connectionSwitch = if ($ConnectionType -eq 'File') { '/F' } else { '/S' }
$arguments = @('DESIGNER', $connectionSwitch, $ConnectionString)
if ($UserName) { $arguments += @('/N', $UserName) }
if ($Password) { $arguments += @('/P', $Password) }
$arguments += @('/RestoreIB', $backupPath, '/Out', $logPath, '-NoTruncate')
$process = Start-Process -FilePath $OnecExecutable -ArgumentList $arguments -Wait -PassThru
if ($process.ExitCode -ne 0) {
    throw "1C restore failed with exit code $($process.ExitCode). See $logPath"
}
[ordered]@{
    restored = $true
    database = $DatabaseId
    backupSha256 = $hash
    finishedAtUtc = (Get-Date).ToUniversalTime().ToString('o')
    logPath = $logPath
} | ConvertTo-Json
