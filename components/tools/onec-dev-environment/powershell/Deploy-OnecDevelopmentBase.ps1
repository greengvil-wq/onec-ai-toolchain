[CmdletBinding(DefaultParameterSetName = 'Plan')]
param(
    [Parameter(Mandatory = $true)][string]$ProfilePath,
    [Parameter(ParameterSetName = 'Plan')][switch]$PlanOnly,
    [Parameter(ParameterSetName = 'Execute', Mandatory = $true)][switch]$Execute,
    [Parameter(ParameterSetName = 'Execute', Mandatory = $true)][string]$Confirmation
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-RequiredFile([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Label not found: $Path"
    }
    return (Resolve-Path -LiteralPath $Path).Path
}

function Invoke-Adapter([string]$Name, [string]$Path, [string]$ResolvedProfile, [string]$Artifacts) {
    $adapter = Resolve-RequiredFile $Path "$Name adapter"
    & $adapter -ProfilePath $ResolvedProfile -ArtifactsDirectory $Artifacts
    if (-not $?) {
        throw "$Name adapter failed"
    }
}

$resolvedProfile = Resolve-RequiredFile $ProfilePath 'Deployment profile'
$profile = Get-Content -LiteralPath $resolvedProfile -Raw -Encoding UTF8 | ConvertFrom-Json

if ($profile.schemaVersion -ne 1) { throw 'Unsupported deployment profile schemaVersion' }
if (-not $profile.databaseId) { throw 'databaseId is required' }
if ($profile.target.type -ne 'File') { throw 'Version 1 supports File targets only' }
if (-not $profile.isolation -or $profile.isolation.disableScheduledJobs -ne $true) {
    throw 'isolation.disableScheduledJobs must be true for a development copy'
}
if ($profile.PSObject.Properties.Name -contains 'password') {
    throw 'Plain-text password fields are prohibited in deployment profiles'
}
if (@($profile.testUsers).Count -eq 0) { throw 'At least one test user is required' }
$duplicateUsers = @($profile.testUsers | Group-Object name | Where-Object Count -gt 1)
if ($duplicateUsers.Count -gt 0) { throw 'Test user names must be unique' }
foreach ($testUser in @($profile.testUsers)) {
    if ($testUser.PSObject.Properties.Name -contains 'password') {
        throw "Plain-text password is prohibited for test user: $($testUser.name)"
    }
    if (-not $testUser.credentialFile) {
        throw "credentialFile is required for test user: $($testUser.name)"
    }
    $testUserCredentialFile = Resolve-RequiredFile ([string]$testUser.credentialFile) "Credential for $($testUser.name)"
    $testUserCredential = Import-Clixml -LiteralPath $testUserCredentialFile
    if ($testUserCredential -isnot [System.Management.Automation.PSCredential]) {
        throw "Credential for $($testUser.name) must be a DPAPI-protected PSCredential CLIXML file"
    }
    if ($testUserCredential.UserName -cne [string]$testUser.name) {
        throw "Credential user name does not match profile user: $($testUser.name)"
    }
    $testUserCredential = $null
}

function ConvertTo-ProcessArgument([string]$Value) {
    return '"' + $Value.Replace('"', '\"') + '"'
}

$sourceDump = Resolve-RequiredFile ([string]$profile.sourceDump) 'Source DT'
$onecExecutable = Resolve-RequiredFile ([string]$profile.onecExecutable) '1C executable'
$credentialFile = Resolve-RequiredFile ([string]$profile.administratorCredentialFile) 'Administrator credential'
$credential = Import-Clixml -LiteralPath $credentialFile
if ($credential -isnot [System.Management.Automation.PSCredential]) {
    throw 'Administrator credential must be a DPAPI-protected PSCredential CLIXML file'
}

$targetPath = [System.IO.Path]::GetFullPath([string]$profile.target.path)
$sourceItem = Get-Item -LiteralPath $sourceDump
$sourceHash = (Get-FileHash -LiteralPath $sourceDump -Algorithm SHA256).Hash.ToLowerInvariant()
$artifacts = [System.IO.Path]::GetFullPath([string]$profile.artifactsDirectory)
$verifiedTools = @()
foreach ($toolArtifact in @($profile.toolArtifacts)) {
    $toolPath = Resolve-RequiredFile ([string]$toolArtifact.path) "Tool artifact $($toolArtifact.id)"
    $toolHash = (Get-FileHash -LiteralPath $toolPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($toolHash -ne ([string]$toolArtifact.sha256).ToLowerInvariant()) {
        throw "Tool artifact checksum mismatch: $($toolArtifact.id)"
    }
    $verifiedTools += [ordered]@{ id = [string]$toolArtifact.id; path = $toolPath; sha256 = $toolHash }
}
$plan = [ordered]@{
    schemaVersion = 1
    databaseId = [string]$profile.databaseId
    createdAtUtc = (Get-Date).ToUniversalTime().ToString('o')
    source = [ordered]@{ path = $sourceDump; sizeBytes = $sourceItem.Length; sha256 = $sourceHash }
    target = [ordered]@{ type = 'File'; path = $targetPath }
    administrator = $credential.UserName
    toolArtifacts = $verifiedTools
    testUsers = @($profile.testUsers)
    isolation = [ordered]@{ disableScheduledJobs = $true }
    stages = @('validate', 'restore', 'verify-administrator', 'tools', 'users')
}

if ($PSCmdlet.ParameterSetName -eq 'Plan') {
    $plan | ConvertTo-Json -Depth 8
    exit 0
}

if ($Confirmation -cne "DEPLOY:$($profile.databaseId)") {
    throw "Confirmation must be exactly DEPLOY:$($profile.databaseId)"
}
if (Test-Path -LiteralPath $targetPath) {
    throw "Target already exists; automatic overwrite is prohibited: $targetPath"
}
foreach ($requiredAdapter in @('users', 'tools')) {
    if (-not $profile.adapters.$requiredAdapter) { throw "$requiredAdapter adapter is required" }
    $null = Resolve-RequiredFile ([string]$profile.adapters.$requiredAdapter) "$requiredAdapter adapter"
}

$null = New-Item -ItemType Directory -Path $artifacts -Force
$planPath = Join-Path $artifacts 'deployment-plan.json'
[System.IO.File]::WriteAllText($planPath, ($plan | ConvertTo-Json -Depth 8), [System.Text.UTF8Encoding]::new($false))

$null = New-Item -ItemType Directory -Path $targetPath
$restoreLog = Join-Path $artifacts 'restore.log'
$restoreArguments = @(
    'DESIGNER',
    '/F', (ConvertTo-ProcessArgument $targetPath),
    '/RestoreIB', (ConvertTo-ProcessArgument $sourceDump),
    '/Out', (ConvertTo-ProcessArgument $restoreLog),
    '-NoTruncate',
    '/DisableStartupDialogs'
) -join ' '
$restore = Start-Process -FilePath $onecExecutable -ArgumentList $restoreArguments -Wait -PassThru
if ($restore.ExitCode -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $targetPath '1Cv8.1CD'))) {
    throw "1C restore failed with exit code $($restore.ExitCode). See $restoreLog"
}

$plainPassword = $credential.GetNetworkCredential().Password
try {
    $verifyLog = Join-Path $artifacts 'verify-administrator.log'
    $verifyParts = @('DESIGNER', '/F', (ConvertTo-ProcessArgument $targetPath), '/N', (ConvertTo-ProcessArgument $credential.UserName))
    if ($plainPassword) { $verifyParts += @('/P', (ConvertTo-ProcessArgument $plainPassword)) }
    $verifyParts += @(
        '/Out', (ConvertTo-ProcessArgument $verifyLog),
        '-NoTruncate',
        '/DisableStartupDialogs',
        '/DumpConfigToFiles', (ConvertTo-ProcessArgument (Join-Path $artifacts 'configuration-info')),
        '-ConfigDumpInfoOnly'
    )
    $verify = Start-Process -FilePath $onecExecutable -ArgumentList ($verifyParts -join ' ') -Wait -PassThru
    if ($verify.ExitCode -ne 0) { throw "Administrator verification failed. See $verifyLog" }
}
finally {
    $plainPassword = $null
}

Invoke-Adapter 'tools' ([string]$profile.adapters.tools) $resolvedProfile $artifacts
Invoke-Adapter 'users' ([string]$profile.adapters.users) $resolvedProfile $artifacts

$result = [ordered]@{
    deployed = $true
    databaseId = [string]$profile.databaseId
    targetPath = $targetPath
    sourceSha256 = $sourceHash
    finishedAtUtc = (Get-Date).ToUniversalTime().ToString('o')
    planPath = $planPath
}
[System.IO.File]::WriteAllText((Join-Path $artifacts 'deployment-result.json'), ($result | ConvertTo-Json -Depth 5), [System.Text.UTF8Encoding]::new($false))
$result | ConvertTo-Json -Depth 5
