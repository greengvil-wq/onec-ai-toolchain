[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$DatabaseId,
    [Parameter(Mandatory = $true)][string]$ConnectionString,
    [ValidateSet('Server', 'File')][string]$ConnectionType = 'Server',
    [Parameter(Mandatory = $true)][string]$OnecExecutable,
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [string]$UserName = '',
    [string]$Password = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $OnecExecutable -PathType Leaf)) {
    throw "1C executable not found: $OnecExecutable"
}

$null = New-Item -ItemType Directory -Path $OutputDirectory -Force
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$backupPath = Join-Path $OutputDirectory "$DatabaseId-$stamp.dt"
$logPath = Join-Path $OutputDirectory "$DatabaseId-$stamp.log"
$manifestPath = Join-Path $OutputDirectory "$DatabaseId-$stamp.backup.json"
$connectionSwitch = if ($ConnectionType -eq 'File') { '/F' } else { '/S' }
$arguments = @('DESIGNER', $connectionSwitch, $ConnectionString)
if ($UserName) { $arguments += @('/N', $UserName) }
if ($Password) { $arguments += @('/P', $Password) }
$arguments += @('/DumpIB', $backupPath, '/Out', $logPath, '-NoTruncate')

$process = Start-Process -FilePath $OnecExecutable -ArgumentList $arguments -Wait -PassThru
if ($process.ExitCode -ne 0) {
    throw "1C backup failed with exit code $($process.ExitCode). See $logPath"
}
if (-not (Test-Path -LiteralPath $backupPath -PathType Leaf)) {
    throw "1C reported success but backup file was not created"
}
$backup = Get-Item -LiteralPath $backupPath
if ($backup.Length -le 0) { throw 'Backup file is empty' }
$hash = (Get-FileHash -LiteralPath $backupPath -Algorithm SHA256).Hash.ToLowerInvariant()
$manifest = [ordered]@{
    schemaVersion = 1
    database = $DatabaseId
    createdAtUtc = (Get-Date).ToUniversalTime().ToString('o')
    backupPath = $backup.FullName
    sha256 = $hash
    sizeBytes = $backup.Length
    verified = $true
    onecExecutable = $OnecExecutable
    logPath = $logPath
}
[System.IO.File]::WriteAllText(
    $manifestPath,
    ($manifest | ConvertTo-Json -Depth 5),
    [System.Text.UTF8Encoding]::new($false)
)
$manifest | Add-Member -NotePropertyName manifestPath -NotePropertyValue $manifestPath
$manifest | ConvertTo-Json -Depth 5
