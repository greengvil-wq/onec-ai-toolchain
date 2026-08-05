Set-StrictMode -Version Latest

function Get-1CJournalSnapshot {
    param([string]$Path)

    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Container)) {
        return @()
    }

    return @(
        Get-ChildItem -LiteralPath $Path -File -Recurse -ErrorAction SilentlyContinue |
            ForEach-Object {
                [PSCustomObject]@{
                    path = $_.FullName
                    length = $_.Length
                    lastWriteTimeUtc = $_.LastWriteTimeUtc.ToString("o")
                }
            }
    )
}

function Get-Changed1CJournalFiles {
    param([object[]]$Before, [object[]]$After)

    $beforeByPath = @{}
    foreach ($item in $Before) { $beforeByPath[$item.path] = $item }
    return @(
        foreach ($item in $After) {
            $previous = $beforeByPath[$item.path]
            if (-not $previous -or
                $previous.length -ne $item.length -or
                $previous.lastWriteTimeUtc -ne $item.lastWriteTimeUtc) {
                $item
            }
        }
    )
}

function Write-1CJournalEvidence {
    param(
        [string]$RegistrationLogPath,
        [string]$TechnologicalLogPath,
        [object[]]$RegistrationBefore,
        [object[]]$TechnologicalBefore,
        [datetime]$StartedAt,
        [string]$OutputPath
    )

    $registrationChanged = @(Get-Changed1CJournalFiles -Before $RegistrationBefore -After @(Get-1CJournalSnapshot $RegistrationLogPath))
    $technologicalChanged = @(Get-Changed1CJournalFiles -Before $TechnologicalBefore -After @(Get-1CJournalSnapshot $TechnologicalLogPath))
    $evidence = [ordered]@{
        startedAt = $StartedAt.ToString("o")
        finishedAt = (Get-Date).ToString("o")
        registrationLog = [ordered]@{
            path = $RegistrationLogPath
            available = [bool]$RegistrationLogPath -and (Test-Path -LiteralPath $RegistrationLogPath)
            changedFiles = $registrationChanged
        }
        technologicalLog = [ordered]@{
            path = $TechnologicalLogPath
            available = [bool]$TechnologicalLogPath -and (Test-Path -LiteralPath $TechnologicalLogPath)
            changedFiles = $technologicalChanged
            note = if ($technologicalChanged.Count -eq 0) {
                "No configured technological-log events were written during the run."
            } else {
                "Changed technological-log files were detected during the run."
            }
        }
    }
    [System.IO.File]::WriteAllText(
        $OutputPath,
        ($evidence | ConvertTo-Json -Depth 10),
        [System.Text.UTF8Encoding]::new($false)
    )
    return $evidence
}
