[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ProfilePath,
    [Parameter(Mandatory = $true)][string]$ArtifactsDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-RequiredFile([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Label not found: $Path"
    }
    return (Resolve-Path -LiteralPath $Path).Path
}

function ConvertTo-ProcessArgument([string]$Value) {
    return '"' + $Value.Replace('"', '\"') + '"'
}

function Get-VerifiedTool([object]$Profile, [string]$Id) {
    $item = @($Profile.toolArtifacts | Where-Object id -eq $Id)
    if ($item.Count -ne 1) { throw "Exactly one $Id artifact is required" }
    $path = Resolve-RequiredFile ([string]$item[0].path) "$Id artifact"
    $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    $expected = ([string]$item[0].sha256).ToLowerInvariant()
    if ($actual -ne $expected) { throw "$Id artifact checksum mismatch" }
    return [ordered]@{ id = $Id; path = $path; sha256 = $actual }
}

$resolvedProfile = Resolve-RequiredFile $ProfilePath 'Deployment profile'
$profile = Get-Content -LiteralPath $resolvedProfile -Raw -Encoding UTF8 | ConvertFrom-Json
if ($profile.target.type -ne 'File') { throw 'Version 1 supports File targets only' }
$targetPath = [System.IO.Path]::GetFullPath([string]$profile.target.path)
if (-not (Test-Path -LiteralPath (Join-Path $targetPath '1Cv8.1CD') -PathType Leaf)) {
    throw "Target infobase is not restored: $targetPath"
}

$onecExecutable = Resolve-RequiredFile ([string]$profile.onecExecutable) '1C executable'
$credentialFile = Resolve-RequiredFile ([string]$profile.administratorCredentialFile) 'Administrator credential'
$credential = Import-Clixml -LiteralPath $credentialFile
if ($credential -isnot [System.Management.Automation.PSCredential]) {
    throw 'Administrator credential must be a DPAPI-protected PSCredential CLIXML file'
}

$yaxunit = Get-VerifiedTool $profile 'yaxunit'
$mcpToolkit = Get-VerifiedTool $profile 'mcp-toolkit'
$null = New-Item -ItemType Directory -Path $ArtifactsDirectory -Force
$toolRuntime = Join-Path $ArtifactsDirectory 'tools'
$null = New-Item -ItemType Directory -Path $toolRuntime -Force
$mcpRuntimePath = Join-Path $toolRuntime 'MCP_Toolkit.epf'
Copy-Item -LiteralPath $mcpToolkit.path -Destination $mcpRuntimePath -Force

$plainPassword = $credential.GetNetworkCredential().Password
try {
    $loadLog = Join-Path $ArtifactsDirectory 'install-yaxunit.log'
    $common = @('DESIGNER', '/F', (ConvertTo-ProcessArgument $targetPath), '/N', (ConvertTo-ProcessArgument $credential.UserName))
    if ($plainPassword) { $common += @('/P', (ConvertTo-ProcessArgument $plainPassword)) }
    $loadParts = $common + @(
        '/LoadCfg', (ConvertTo-ProcessArgument $yaxunit.path),
        '-Extension', 'YAXUNIT',
        '/Out', (ConvertTo-ProcessArgument $loadLog),
        '-NoTruncate',
        '/DisableStartupDialogs'
    )
    $load = Start-Process -FilePath $onecExecutable -ArgumentList ($loadParts -join ' ') -Wait -PassThru
    if ($load.ExitCode -ne 0) { throw "YAxUnit load failed. See $loadLog" }

    $updateLog = Join-Path $ArtifactsDirectory 'update-yaxunit.log'
    $updateParts = $common + @(
        '/UpdateDBCfg',
        '-Extension', 'YAXUNIT',
        '/Out', (ConvertTo-ProcessArgument $updateLog),
        '-NoTruncate',
        '/DisableStartupDialogs'
    )
    $update = Start-Process -FilePath $onecExecutable -ArgumentList ($updateParts -join ' ') -Wait -PassThru
    if ($update.ExitCode -ne 0) { throw "YAxUnit database update failed. See $updateLog" }
}
finally {
    $plainPassword = $null
}

$result = [ordered]@{
    schemaVersion = 1
    installed = $true
    target = $targetPath
    yaxunit = $yaxunit
    mcpToolkit = [ordered]@{
        id = $mcpToolkit.id
        path = $mcpRuntimePath
        sha256 = $mcpToolkit.sha256
    }
    finishedAtUtc = (Get-Date).ToUniversalTime().ToString('o')
}
$resultPath = Join-Path $ArtifactsDirectory 'development-tools.json'
[System.IO.File]::WriteAllText($resultPath, ($result | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
$result | ConvertTo-Json -Depth 6
