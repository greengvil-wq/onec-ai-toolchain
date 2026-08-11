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

function Protect-SecretFile([string]$Path) {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $security = [System.Security.AccessControl.FileSecurity]::new()
    $security.SetAccessRuleProtection($true, $false)
    $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $identity,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $security.AddAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $security
}

$resolvedProfile = Resolve-RequiredFile $ProfilePath 'Deployment profile'
$profile = Get-Content -LiteralPath $resolvedProfile -Raw -Encoding UTF8 | ConvertFrom-Json
if ($profile.target.type -ne 'File') { throw 'Version 1 supports File targets only' }

$targetPath = [System.IO.Path]::GetFullPath([string]$profile.target.path)
if (-not (Test-Path -LiteralPath (Join-Path $targetPath '1Cv8.1CD') -PathType Leaf)) {
    throw "Target infobase is not restored: $targetPath"
}

$onecExecutable = Resolve-RequiredFile ([string]$profile.onecExecutable) '1C executable'
$administratorCredentialFile = Resolve-RequiredFile ([string]$profile.administratorCredentialFile) 'Administrator credential'
$administratorCredential = Import-Clixml -LiteralPath $administratorCredentialFile
if ($administratorCredential -isnot [System.Management.Automation.PSCredential]) {
    throw 'Administrator credential must be a DPAPI-protected PSCredential CLIXML file'
}

$users = @($profile.testUsers)
if ($users.Count -eq 0) { throw 'At least one test user is required' }
$duplicateUsers = @($users | Group-Object name | Where-Object Count -gt 1)
if ($duplicateUsers.Count -gt 0) { throw 'Test user names must be unique' }

$userPayload = @()
foreach ($userDescription in $users) {
    if (-not $userDescription.credentialFile) {
        throw "credentialFile is required for test user: $($userDescription.name)"
    }
    $credentialPath = Resolve-RequiredFile ([string]$userDescription.credentialFile) "Credential for $($userDescription.name)"
    $credential = Import-Clixml -LiteralPath $credentialPath
    if ($credential -isnot [System.Management.Automation.PSCredential]) {
        throw "Credential for $($userDescription.name) must be a DPAPI-protected PSCredential CLIXML file"
    }
    if ($credential.UserName -cne [string]$userDescription.name) {
        throw "Credential user name does not match profile user: $($userDescription.name)"
    }
    $userPayload += [ordered]@{
        name = [string]$userDescription.name
        password = $credential.GetNetworkCredential().Password
    }
    $credential = $null
}

$componentRoot = Split-Path -Parent $PSScriptRoot
$sourceRoot = Join-Path $componentRoot 'onec\ProvisionTestUsers\ProvisionTestUsers.xml'
$null = Resolve-RequiredFile $sourceRoot 'ProvisionTestUsers source root'
$null = New-Item -ItemType Directory -Path $ArtifactsDirectory -Force
$runtimeDirectory = Join-Path $ArtifactsDirectory 'runtime'
$null = New-Item -ItemType Directory -Path $runtimeDirectory -Force
$processorPath = Join-Path $runtimeDirectory 'ProvisionTestUsers.epf'
$buildLog = Join-Path $ArtifactsDirectory 'build-provision-test-users.log'

$buildParts = @(
    'DESIGNER',
    '/LoadExternalDataProcessorOrReportFromFiles', (ConvertTo-ProcessArgument $sourceRoot), (ConvertTo-ProcessArgument $processorPath),
    '/Out', (ConvertTo-ProcessArgument $buildLog),
    '-NoTruncate',
    '/DisableStartupDialogs'
)
$build = Start-Process -FilePath $onecExecutable -ArgumentList ($buildParts -join ' ') -Wait -PassThru
if ($build.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $processorPath -PathType Leaf)) {
    throw "ProvisionTestUsers build failed with exit code $($build.ExitCode). See $buildLog"
}

$resultPath = Join-Path $ArtifactsDirectory 'test-users.json'
if (Test-Path -LiteralPath $resultPath) { Remove-Item -LiteralPath $resultPath -Force }
$secretDirectory = Join-Path $env:LOCALAPPDATA 'onec-ai-toolchain\secrets'
$null = New-Item -ItemType Directory -Path $secretDirectory -Force
$secretPath = Join-Path $secretDirectory ("provision-users-{0}.json" -f [guid]::NewGuid().ToString('N'))
$input = [ordered]@{ schemaVersion = 1; resultPath = $resultPath; users = $userPayload }
[System.IO.File]::WriteAllText($secretPath, ($input | ConvertTo-Json -Depth 5), [System.Text.UTF8Encoding]::new($false))
Protect-SecretFile $secretPath
$userPayload = $null
$input = $null

$plainAdministratorPassword = $administratorCredential.GetNetworkCredential().Password
$process = $null
try {
    $runLog = Join-Path $ArtifactsDirectory 'provision-test-users.log'
    $runParts = @('ENTERPRISE', '/F', (ConvertTo-ProcessArgument $targetPath), '/N', (ConvertTo-ProcessArgument $administratorCredential.UserName))
    if ($plainAdministratorPassword) { $runParts += @('/P', (ConvertTo-ProcessArgument $plainAdministratorPassword)) }
    $runParts += @(
        '/Execute', (ConvertTo-ProcessArgument $processorPath),
        '/C', (ConvertTo-ProcessArgument $secretPath),
        '/Out', (ConvertTo-ProcessArgument $runLog),
        '-NoTruncate',
        '/DisableStartupDialogs',
        '/DisableStartupMessages'
    )
    $process = Start-Process -FilePath $onecExecutable -ArgumentList ($runParts -join ' ') -PassThru
    $deadline = (Get-Date).AddMinutes(5)
    while (-not (Test-Path -LiteralPath $resultPath -PathType Leaf) -and -not $process.HasExited -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        $process.Refresh()
    }
    if (-not (Test-Path -LiteralPath $resultPath -PathType Leaf)) {
        throw "Test user provisioning did not produce a result. See $runLog"
    }
    $result = Get-Content -LiteralPath $resultPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $result.success) { throw "Test user provisioning failed: $($result.error)" }
    if (@($result.updatedUsers).Count -ne $users.Count) {
        throw 'Test user provisioning returned an unexpected user count'
    }
}
finally {
    $plainAdministratorPassword = $null
    $administratorCredential = $null
    if ($process -and -not $process.HasExited) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $secretPath -Force -ErrorAction SilentlyContinue
}

[ordered]@{
    schemaVersion = 1
    provisioned = $true
    target = $targetPath
    users = @($result.updatedUsers)
    finishedAtUtc = (Get-Date).ToUniversalTime().ToString('o')
} | ConvertTo-Json -Depth 4
