[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Failures = New-Object 'System.Collections.Generic.List[string]'

$ProfilesPath = Join-Path $Root 'profiles'
$SkillsPath = Join-Path $Root 'components/skills'
$OnecTestPath = Join-Path $Root 'components/tools/onec-test'
$OnecTestSchemasPath = Join-Path $OnecTestPath 'schemas'
$OnecTestExamplesPath = Join-Path $OnecTestPath 'examples'
$OnecTestPowerShellPath = Join-Path $OnecTestPath 'powershell'
$OnecScenarioPath = Join-Path $Root 'components/tools/onec-scenario'
$OnecScenarioRuntime = Join-Path $OnecScenarioPath 'runtime/onec_scenario.py'
$OnecScenarioTests = Join-Path $OnecScenarioPath 'tests'
$OnecScenarioSchema = Join-Path $OnecScenarioPath 'schemas/scenario.schema.json'
$OnecScenarioResultSchema = Join-Path $OnecScenarioPath 'schemas/result.schema.json'
$OnecScenarioConfigSchema = Join-Path $OnecScenarioPath 'schemas/playwright-config.schema.json'
$OnecScenarioExample = Join-Path $OnecScenarioPath 'examples/scenario.json'
$OnecScenarioConfigExample = Join-Path $OnecScenarioPath 'config/playwright.example.json'
$OnecSandboxPath = Join-Path $Root 'components/tools/onec-sandbox'
$OnecSandboxRuntime = Join-Path $OnecSandboxPath 'runtime/onec_sandbox.py'
$OnecSandboxTests = Join-Path $OnecSandboxPath 'tests'
$OnecSandboxExample = Join-Path $OnecSandboxPath 'config/registry.example.json'
$OnecSandboxPowerShell = Join-Path $OnecSandboxPath 'powershell'
$OnecDevEnvironmentPath = Join-Path $Root 'components/tools/onec-dev-environment'
$OnecDevEnvironmentScript = Join-Path $OnecDevEnvironmentPath 'powershell/Deploy-OnecDevelopmentBase.ps1'
$OnecDevEnvironmentInstaller = Join-Path $OnecDevEnvironmentPath 'powershell/Install-OnecDevelopmentTools.ps1'
$OnecDevEnvironmentUserProvisioner = Join-Path $OnecDevEnvironmentPath 'powershell/Provision-OnecTestUsers.ps1'
$OnecDevEnvironmentUserProcessorRoot = Join-Path $OnecDevEnvironmentPath 'onec/ProvisionTestUsers/ProvisionTestUsers.xml'
$OnecDevEnvironmentUserProcessorForm = Join-Path $OnecDevEnvironmentPath 'onec/ProvisionTestUsers/ProvisionTestUsers/Forms/Main.xml'
$OnecDevEnvironmentUserProcessorLayout = Join-Path $OnecDevEnvironmentPath 'onec/ProvisionTestUsers/ProvisionTestUsers/Forms/Main/Ext/Form.xml'
$OnecDevEnvironmentUserProcessorModule = Join-Path $OnecDevEnvironmentPath 'onec/ProvisionTestUsers/ProvisionTestUsers/Forms/Main/Ext/Form/Module.bsl'
$OnecDevEnvironmentExample = Join-Path $OnecDevEnvironmentPath 'config/deployment.example.json'
$OnecDevelopmentVendorPath = Join-Path $Root 'components/vendor/onec-development-tools'
$OnecDevelopmentVendorManifest = Join-Path $OnecDevelopmentVendorPath 'manifest.json'

function Read-JsonFile {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Test-RequiredProperties {
    param(
        [Parameter(Mandatory = $true)]
        [object]$Value,

        [Parameter(Mandatory = $true)]
        [object[]]$Required,

        [Parameter(Mandatory = $true)]
        [string]$Context
    )

    $PropertyNames = @($Value.PSObject.Properties.Name)
    foreach ($Property in $Required) {
        if ($PropertyNames -notcontains [string]$Property) {
            $Failures.Add("Missing property '$Property' in $Context")
        }
    }
}

if (-not (Test-Path -LiteralPath $ProfilesPath -PathType Container)) {
    throw "Profiles directory not found: $ProfilesPath"
}

if (-not (Test-Path -LiteralPath $SkillsPath -PathType Container)) {
    throw "Skills directory not found: $SkillsPath"
}

$Profiles = @(Get-ChildItem -LiteralPath $ProfilesPath -Filter '*.json' -File)
$ProfileNames = @{}

foreach ($ProfileFile in $Profiles) {
    try {
        $Profile = Get-Content -LiteralPath $ProfileFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json

        if (-not $Profile.name) {
            $Failures.Add("Missing name: $($ProfileFile.Name)")
        }
        else {
            $ProfileNames[[string]$Profile.name] = $true
        }

        if (-not $Profile.version) {
            $Failures.Add("Missing version: $($ProfileFile.Name)")
        }

        foreach ($Entry in @($Profile.entries)) {
            $SourceValue = [string]$Entry.source
            $TargetValue = [string]$Entry.target
            $Source = Join-Path $Root $SourceValue

            if (-not (Test-Path -LiteralPath $Source)) {
                $Failures.Add("Source not found '$SourceValue' in $($ProfileFile.Name)")
            }

            if ([System.IO.Path]::IsPathRooted($SourceValue) -or
                [System.IO.Path]::IsPathRooted($TargetValue)) {
                $Failures.Add("Absolute path in $($ProfileFile.Name): $SourceValue -> $TargetValue")
            }
        }
    }
    catch {
        $Failures.Add("Invalid JSON $($ProfileFile.Name): $($_.Exception.Message)")
    }
}

foreach ($ProfileFile in $Profiles) {
    try {
        $Profile = Get-Content -LiteralPath $ProfileFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if (($Profile.PSObject.Properties.Name -contains 'extends') -and $Profile.extends) {
            if (-not $ProfileNames.ContainsKey([string]$Profile.extends)) {
                $Failures.Add("Base profile not found '$($Profile.extends)' in $($ProfileFile.Name)")
            }
        }
    }
    catch {
        # JSON errors are reported above.
    }
}

$Skills = @(Get-ChildItem -LiteralPath $SkillsPath -Directory)
foreach ($Skill in $Skills) {
    $SkillFile = Join-Path $Skill.FullName 'SKILL.md'

    if (-not (Test-Path -LiteralPath $SkillFile -PathType Leaf)) {
        $Failures.Add("Missing SKILL.md: $($Skill.Name)")
        continue
    }

    $Text = Get-Content -LiteralPath $SkillFile -Raw -Encoding UTF8
    if ($Text -notmatch '(?s)^---\s*.*?name:\s*[^\r\n]+.*?description:\s*[^\r\n]+.*?---') {
        $Failures.Add("Invalid front matter: $($Skill.Name)")
    }
}

$PlanSchemaPath = Join-Path $OnecTestSchemasPath 'plan.schema.json'
$DoctorSchemaPath = Join-Path $OnecTestSchemasPath 'doctor.schema.json'
$ResultSchemaPath = Join-Path $OnecTestSchemasPath 'result.schema.json'
$RunSchemaPath = Join-Path $OnecTestSchemasPath 'run.schema.json'
$MetricsSchemaPath = Join-Path $OnecTestSchemasPath 'metrics.schema.json'
$MetricsPolicySchemaPath = Join-Path $OnecTestSchemasPath 'metrics-policy.schema.json'
$ReportSchemaPath = Join-Path $OnecTestSchemasPath 'report.schema.json'
$AnalysisSchemaPath = Join-Path $OnecTestSchemasPath 'analysis.schema.json'
$PlanExamplePath = Join-Path $OnecTestExamplesPath 'plan.json'
$DoctorExamplePath = Join-Path $OnecTestExamplesPath 'doctor.json'
$ResultExamplePath = Join-Path $OnecTestExamplesPath 'result.json'
$RunExamplePath = Join-Path $OnecTestExamplesPath 'run.json'
$MetricsExamplePath = Join-Path $OnecTestExamplesPath 'metrics.json'
$MetricsPolicyExamplePath = Join-Path $OnecTestPath 'config\metrics-policy.example.json'
$ReportExamplePath = Join-Path $OnecTestExamplesPath 'report.json'
$AnalysisExamplePath = Join-Path $OnecTestExamplesPath 'analysis.json'

$ContractFiles = @(
    $PlanSchemaPath,
    $DoctorSchemaPath,
    $ResultSchemaPath,
    $RunSchemaPath,
    $MetricsSchemaPath,
    $MetricsPolicySchemaPath,
    $ReportSchemaPath,
    $AnalysisSchemaPath,
    $PlanExamplePath,
    $DoctorExamplePath,
    $ResultExamplePath,
    $RunExamplePath,
    $MetricsExamplePath,
    $MetricsPolicyExamplePath,
    $ReportExamplePath,
    $AnalysisExamplePath
)

foreach ($ContractFile in $ContractFiles) {
    if (-not (Test-Path -LiteralPath $ContractFile -PathType Leaf)) {
        $Failures.Add("Missing onec-test contract file: $ContractFile")
    }
}

if ($ContractFiles.Where({ Test-Path -LiteralPath $_ -PathType Leaf }).Count -eq $ContractFiles.Count) {
    try {
        $PlanSchema = Read-JsonFile -Path $PlanSchemaPath
        $DoctorSchema = Read-JsonFile -Path $DoctorSchemaPath
        $ResultSchema = Read-JsonFile -Path $ResultSchemaPath
        $RunSchema = Read-JsonFile -Path $RunSchemaPath
        $MetricsSchema = Read-JsonFile -Path $MetricsSchemaPath
        $MetricsPolicySchema = Read-JsonFile -Path $MetricsPolicySchemaPath
        $ReportSchema = Read-JsonFile -Path $ReportSchemaPath
        $AnalysisSchema = Read-JsonFile -Path $AnalysisSchemaPath
        $PlanExample = Read-JsonFile -Path $PlanExamplePath
        $DoctorExample = Read-JsonFile -Path $DoctorExamplePath
        $ResultExample = Read-JsonFile -Path $ResultExamplePath
        $RunExample = Read-JsonFile -Path $RunExamplePath
        $MetricsExample = Read-JsonFile -Path $MetricsExamplePath
        $MetricsPolicyExample = Read-JsonFile -Path $MetricsPolicyExamplePath
        $ReportExample = Read-JsonFile -Path $ReportExamplePath
        $AnalysisExample = Read-JsonFile -Path $AnalysisExamplePath

        if ($PlanSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in plan.schema.json')
        }

        if ($ResultSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in result.schema.json')
        }

        if ($DoctorSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in doctor.schema.json')
        }

        if ($RunSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in run.schema.json')
        }

        if ($MetricsSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in metrics.schema.json')
        }

        if ($MetricsPolicySchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in metrics-policy.schema.json')
        }

        if ($ReportSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema' -or
            $AnalysisSchema.'$schema' -ne 'https://json-schema.org/draft/2020-12/schema') {
            $Failures.Add('Unexpected JSON Schema dialect in report or analysis schema')
        }

        if ($PlanSchema.properties.schemaVersion.const -ne 1 -or
            $DoctorSchema.properties.schemaVersion.const -ne 1 -or
            $ResultSchema.properties.schemaVersion.const -ne 1 -or
            $RunSchema.properties.schemaVersion.const -ne 1 -or
            $MetricsSchema.properties.schemaVersion.const -ne 1 -or
            $MetricsPolicySchema.properties.schemaVersion.const -ne 1 -or
            $ReportSchema.properties.schemaVersion.const -ne 1 -or
            $AnalysisSchema.properties.schemaVersion.const -ne 1) {
            $Failures.Add('onec-test schemaVersion must be 1')
        }

        Test-RequiredProperties `
            -Value $PlanExample `
            -Required @($PlanSchema.required) `
            -Context 'examples/plan.json'

        Test-RequiredProperties `
            -Value $DoctorExample `
            -Required @($DoctorSchema.required) `
            -Context 'examples/doctor.json'

        Test-RequiredProperties `
            -Value $ResultExample `
            -Required @($ResultSchema.required) `
            -Context 'examples/result.json'

        Test-RequiredProperties `
            -Value $RunExample `
            -Required @($RunSchema.required) `
            -Context 'examples/run.json'

        Test-RequiredProperties `
            -Value $MetricsExample `
            -Required @($MetricsSchema.required) `
            -Context 'examples/metrics.json'

        Test-RequiredProperties `
            -Value $MetricsPolicyExample `
            -Required @($MetricsPolicySchema.required) `
            -Context 'config/metrics-policy.example.json'

        Test-RequiredProperties -Value $ReportExample -Required @($ReportSchema.required) -Context 'examples/report.json'
        Test-RequiredProperties -Value $AnalysisExample -Required @($AnalysisSchema.required) -Context 'examples/analysis.json'

        if ($PlanExample.schemaVersion -ne $PlanSchema.properties.schemaVersion.const) {
            $Failures.Add('Schema version mismatch in examples/plan.json')
        }

        if ($ResultExample.schemaVersion -ne $ResultSchema.properties.schemaVersion.const) {
            $Failures.Add('Schema version mismatch in examples/result.json')
        }

        if ($DoctorExample.schemaVersion -ne $DoctorSchema.properties.schemaVersion.const) {
            $Failures.Add('Schema version mismatch in examples/doctor.json')
        }

        if ($RunExample.schemaVersion -ne $RunSchema.properties.schemaVersion.const) {
            $Failures.Add('Schema version mismatch in examples/run.json')
        }

        $AllowedRisks = @($PlanSchema.properties.risk.enum)
        if ($AllowedRisks -notcontains [string]$PlanExample.risk) {
            $Failures.Add("Invalid risk '$($PlanExample.risk)' in examples/plan.json")
        }

        $AllowedCoverageStatuses = @($PlanSchema.properties.coverage.properties.status.enum)
        if ($AllowedCoverageStatuses -notcontains [string]$PlanExample.coverage.status) {
            $Failures.Add("Invalid coverage status '$($PlanExample.coverage.status)' in examples/plan.json")
        }

        if (@($PlanExample.checks).Count -eq 0) {
            $Failures.Add('No checks in examples/plan.json')
        }

        foreach ($Check in @($PlanExample.checks)) {
            Test-RequiredProperties `
                -Value $Check `
                -Required @($PlanSchema.'$defs'.check.required) `
                -Context "plan check '$($Check.id)'"

            if ($Check.required -and @($Check.requiredBy).Count -eq 0) {
                $Failures.Add("Required check '$($Check.id)' has no requiredBy reasons")
            }
        }

        $AllowedResultStatuses = @($ResultSchema.properties.status.enum)
        if ($AllowedResultStatuses -notcontains [string]$ResultExample.status) {
            $Failures.Add("Invalid status '$($ResultExample.status)' in examples/result.json")
        }

        $AllowedCheckStatuses = @($ResultSchema.'$defs'.checkResult.properties.status.enum)
        foreach ($Check in @($ResultExample.checks)) {
            Test-RequiredProperties `
                -Value $Check `
                -Required @($ResultSchema.'$defs'.checkResult.required) `
                -Context "result check '$($Check.id)'"

            if ($AllowedCheckStatuses -notcontains [string]$Check.status) {
                $Failures.Add("Invalid check status '$($Check.status)' in examples/result.json")
            }

            if ([long]$Check.durationMs -lt 0) {
                $Failures.Add("Negative duration for check '$($Check.id)' in examples/result.json")
            }
        }

        if ($ResultExample.status -eq 'pass' -and
            (@($ResultExample.failures).Count -gt 0 -or
             @($ResultExample.uncoveredRisks).Count -gt 0)) {
            $Failures.Add('Passing result cannot contain failures or uncovered risks')
        }

        $AllowedRunStatuses = @($RunSchema.properties.status.enum)
        if ($AllowedRunStatuses -notcontains [string]$RunExample.status) {
            $Failures.Add("Invalid status '$($RunExample.status)' in examples/run.json")
        }

        $AllowedDoctorStatuses = @($DoctorSchema.properties.status.enum)
        if ($AllowedDoctorStatuses -notcontains [string]$DoctorExample.status) {
            $Failures.Add("Invalid status '$($DoctorExample.status)' in examples/doctor.json")
        }

        $AllowedDoctorCheckStatuses = @($DoctorSchema.'$defs'.check.properties.status.enum)
        foreach ($Check in @($DoctorExample.checks)) {
            Test-RequiredProperties `
                -Value $Check `
                -Required @($DoctorSchema.'$defs'.check.required) `
                -Context "doctor check '$($Check.id)'"

            if ($AllowedDoctorCheckStatuses -notcontains [string]$Check.status) {
                $Failures.Add("Invalid check status '$($Check.status)' in examples/doctor.json")
            }

            if ($Check.required -and $Check.status -eq 'warn') {
                $Failures.Add("Required doctor check '$($Check.id)' cannot be a warning")
            }
        }
    }
    catch {
        $Failures.Add("Invalid onec-test contract: $($_.Exception.Message)")
    }
}

$OnecTestRuntime = Join-Path $OnecTestPath 'runtime/onec_test.py'
$OnecTestTests = Join-Path $OnecTestPath 'tests'

if (-not (Test-Path -LiteralPath $OnecTestRuntime -PathType Leaf)) {
    $Failures.Add("Missing onec-test runtime: $OnecTestRuntime")
}

if (-not (Test-Path -LiteralPath $OnecTestTests -PathType Container)) {
    $Failures.Add("Missing onec-test tests: $OnecTestTests")
}

if ((Test-Path -LiteralPath $OnecTestRuntime -PathType Leaf) -and
    (Test-Path -LiteralPath $OnecTestTests -PathType Container)) {
    $PythonCommand = Get-Command 'py' -ErrorAction SilentlyContinue
    $PythonArguments = @('-3')

    if (-not $PythonCommand) {
        $PythonCommand = Get-Command 'python' -ErrorAction SilentlyContinue
        $PythonArguments = @()
    }

    if (-not $PythonCommand) {
        $Failures.Add('Python 3 command not found for onec-test tests')
    }
    else {
        & $PythonCommand.Source @PythonArguments `
            -m unittest discover `
            -s $OnecTestTests `
            -p 'test_*.py'

        if ($LASTEXITCODE -ne 0) {
            $Failures.Add("onec-test unit tests failed with exit code $LASTEXITCODE")
        }
    }
}

if (-not (Test-Path -LiteralPath $OnecTestPowerShellPath -PathType Container)) {
    $Failures.Add("Missing onec-test PowerShell helpers: $OnecTestPowerShellPath")
}
else {
    foreach ($PowerShellFile in @(Get-ChildItem -LiteralPath $OnecTestPowerShellPath -Filter '*.ps1' -File)) {
        $Bytes = [System.IO.File]::ReadAllBytes($PowerShellFile.FullName)
        $HasUtf8Bom = $Bytes.Length -ge 3 -and
            $Bytes[0] -eq 0xEF -and $Bytes[1] -eq 0xBB -and $Bytes[2] -eq 0xBF
        if (-not $HasUtf8Bom) {
            $Failures.Add("PowerShell helper must use UTF-8 BOM: $($PowerShellFile.Name)")
        }

        $Tokens = $null
        $ParseErrors = $null
        [System.Management.Automation.Language.Parser]::ParseFile(
            $PowerShellFile.FullName,
            [ref]$Tokens,
            [ref]$ParseErrors
        ) | Out-Null
        foreach ($ParseError in @($ParseErrors)) {
            $Failures.Add("PowerShell syntax error in $($PowerShellFile.Name): $($ParseError.Message)")
        }
    }
}

foreach ($SandboxFile in @($OnecSandboxRuntime, $OnecSandboxExample)) {
    if (-not (Test-Path -LiteralPath $SandboxFile -PathType Leaf)) {
        $Failures.Add("Missing onec-sandbox file: $SandboxFile")
    }
}

if (-not (Test-Path -LiteralPath $OnecSandboxTests -PathType Container)) {
    $Failures.Add("Missing onec-sandbox tests: $OnecSandboxTests")
}
elseif ($PythonCommand) {
    & $PythonCommand.Source @PythonArguments `
        -m unittest discover `
        -s $OnecSandboxTests `
        -p 'test_*.py'

    if ($LASTEXITCODE -ne 0) {
        $Failures.Add("onec-sandbox unit tests failed with exit code $LASTEXITCODE")
    }
}

if (-not (Test-Path -LiteralPath $OnecSandboxPowerShell -PathType Container)) {
    $Failures.Add("Missing onec-sandbox PowerShell helpers: $OnecSandboxPowerShell")
}
else {
    foreach ($PowerShellFile in @(Get-ChildItem -LiteralPath $OnecSandboxPowerShell -Filter '*.ps1' -File)) {
        $Tokens = $null
        $ParseErrors = $null
        [System.Management.Automation.Language.Parser]::ParseFile(
            $PowerShellFile.FullName,
            [ref]$Tokens,
            [ref]$ParseErrors
        ) | Out-Null
        foreach ($ParseError in @($ParseErrors)) {
            $Failures.Add("PowerShell syntax error in $($PowerShellFile.Name): $($ParseError.Message)")
        }
    }
}

foreach ($DevEnvironmentFile in @(
    $OnecDevEnvironmentScript,
    $OnecDevEnvironmentInstaller,
    $OnecDevEnvironmentUserProvisioner,
    $OnecDevEnvironmentUserProcessorRoot,
    $OnecDevEnvironmentUserProcessorForm,
    $OnecDevEnvironmentUserProcessorLayout,
    $OnecDevEnvironmentUserProcessorModule,
    $OnecDevEnvironmentExample
)) {
    if (-not (Test-Path -LiteralPath $DevEnvironmentFile -PathType Leaf)) {
        $Failures.Add("Missing onec-dev-environment file: $DevEnvironmentFile")
    }
}
if (Test-Path -LiteralPath $OnecDevEnvironmentExample -PathType Leaf) {
    try {
        $DeploymentExample = Read-JsonFile -Path $OnecDevEnvironmentExample
        Test-RequiredProperties -Value $DeploymentExample `
            -Required @('schemaVersion', 'databaseId', 'sourceDump', 'target', 'onecExecutable', 'administratorCredentialFile', 'isolation', 'testUsers', 'adapters') `
            -Context 'onec-dev-environment example'
        if ($DeploymentExample.isolation.disableScheduledJobs -ne $true) {
            $Failures.Add('onec-dev-environment example must disable scheduled jobs')
        }
        if ($DeploymentExample.PSObject.Properties.Name -contains 'password') {
            $Failures.Add('onec-dev-environment example must not contain a password field')
        }
        foreach ($TestUser in @($DeploymentExample.testUsers)) {
            if (-not $TestUser.credentialFile) {
                $Failures.Add("onec-dev-environment test user is missing credentialFile: $($TestUser.name)")
            }
            if ($TestUser.PSObject.Properties.Name -contains 'password') {
                $Failures.Add("onec-dev-environment test user contains a prohibited password field: $($TestUser.name)")
            }
        }
    }
    catch {
        $Failures.Add("Invalid onec-dev-environment example: $($_.Exception.Message)")
    }
}
foreach ($DevEnvironmentScript in @($OnecDevEnvironmentScript, $OnecDevEnvironmentInstaller, $OnecDevEnvironmentUserProvisioner)) {
    if (Test-Path -LiteralPath $DevEnvironmentScript -PathType Leaf) {
        $Tokens = $null
        $ParseErrors = $null
        [System.Management.Automation.Language.Parser]::ParseFile(
            $DevEnvironmentScript,
            [ref]$Tokens,
            [ref]$ParseErrors
        ) | Out-Null
        foreach ($ParseError in @($ParseErrors)) {
            $Failures.Add("PowerShell syntax error in onec-dev-environment: $($ParseError.Message)")
        }
    }
}

$OnecScenarioFiles = @(
    $OnecScenarioRuntime,
    $OnecScenarioSchema,
    $OnecScenarioResultSchema,
    $OnecScenarioConfigSchema,
    $OnecScenarioExample,
    $OnecScenarioConfigExample
)
foreach ($ScenarioFile in $OnecScenarioFiles) {
    if (-not (Test-Path -LiteralPath $ScenarioFile -PathType Leaf)) {
        $Failures.Add("Missing onec-scenario file: $ScenarioFile")
    }
}
if ($OnecScenarioFiles.Where({ Test-Path -LiteralPath $_ -PathType Leaf }).Count -eq $OnecScenarioFiles.Count) {
    try {
        $ScenarioSchema = Read-JsonFile -Path $OnecScenarioSchema
        $ScenarioResultSchema = Read-JsonFile -Path $OnecScenarioResultSchema
        $ScenarioConfigSchema = Read-JsonFile -Path $OnecScenarioConfigSchema
        $ScenarioExample = Read-JsonFile -Path $OnecScenarioExample
        $ScenarioConfigExample = Read-JsonFile -Path $OnecScenarioConfigExample
        if ($ScenarioSchema.properties.schemaVersion.const -ne 1 -or
            $ScenarioResultSchema.properties.schemaVersion.const -ne 1 -or
            $ScenarioConfigSchema.properties.schemaVersion.const -ne 1 -or
            $ScenarioExample.schemaVersion -ne 1 -or
            $ScenarioConfigExample.schemaVersion -ne 1) {
            $Failures.Add('onec-scenario schemaVersion must be 1')
        }
        Test-RequiredProperties -Value $ScenarioExample -Required @($ScenarioSchema.required) -Context 'onec-scenario example'
        if (@($ScenarioExample.steps).Count -eq 0) {
            $Failures.Add('onec-scenario example has no steps')
        }
        $SerializedConfig = $ScenarioConfigExample | ConvertTo-Json -Depth 20
        if ($SerializedConfig -match '(?i)"password"\s*:') {
            $Failures.Add('onec-scenario example config must not contain a password')
        }
    }
    catch {
        $Failures.Add("Invalid onec-scenario contract: $($_.Exception.Message)")
    }
}
if (-not (Test-Path -LiteralPath $OnecScenarioTests -PathType Container)) {
    $Failures.Add("Missing onec-scenario tests: $OnecScenarioTests")
}
elseif ($PythonCommand) {
    & $PythonCommand.Source @PythonArguments `
        -m unittest discover `
        -s $OnecScenarioTests `
        -p 'test_*.py'
    if ($LASTEXITCODE -ne 0) {
        $Failures.Add("onec-scenario unit tests failed with exit code $LASTEXITCODE")
    }
}
foreach ($DevEnvironmentXml in @($OnecDevEnvironmentUserProcessorRoot, $OnecDevEnvironmentUserProcessorForm, $OnecDevEnvironmentUserProcessorLayout)) {
    if (Test-Path -LiteralPath $DevEnvironmentXml -PathType Leaf) {
        try {
            $null = [xml](Get-Content -LiteralPath $DevEnvironmentXml -Raw -Encoding UTF8)
        }
        catch {
            $Failures.Add("Invalid onec-dev-environment XML: $DevEnvironmentXml - $($_.Exception.Message)")
        }
    }
}

if (-not (Test-Path -LiteralPath $OnecDevelopmentVendorManifest -PathType Leaf)) {
    $Failures.Add("Missing development tools manifest: $OnecDevelopmentVendorManifest")
}
else {
    try {
        $VendorManifest = Read-JsonFile -Path $OnecDevelopmentVendorManifest
        foreach ($Artifact in @($VendorManifest.artifacts)) {
            Test-RequiredProperties -Value $Artifact `
                -Required @('id', 'version', 'path', 'sha256', 'source', 'license', 'licensePath') `
                -Context "vendor artifact $($Artifact.id)"
            $ArtifactPath = Join-Path $OnecDevelopmentVendorPath ([string]$Artifact.path)
            $LicensePath = Join-Path $OnecDevelopmentVendorPath ([string]$Artifact.licensePath)
            if (-not (Test-Path -LiteralPath $ArtifactPath -PathType Leaf)) {
                $Failures.Add("Missing vendor artifact: $ArtifactPath")
                continue
            }
            if (-not (Test-Path -LiteralPath $LicensePath -PathType Leaf)) {
                $Failures.Add("Missing vendor license: $LicensePath")
            }
            $ActualHash = (Get-FileHash -LiteralPath $ArtifactPath -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($ActualHash -ne ([string]$Artifact.sha256).ToLowerInvariant()) {
                $Failures.Add("Vendor artifact checksum mismatch: $($Artifact.id)")
            }
        }
    }
    catch {
        $Failures.Add("Invalid development tools manifest: $($_.Exception.Message)")
    }
}
if ($Failures.Count -gt 0) {
    foreach ($Failure in $Failures) {
        Write-Error $Failure
    }
    exit 1
}

Write-Host "Checks passed: profiles $($Profiles.Count), skills $($Skills.Count), onec-test contracts 8."
