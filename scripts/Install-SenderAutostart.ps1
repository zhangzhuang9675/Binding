[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)][string]$ConfigPath,
    [string]$PythonPath = 'python',
    [string]$TaskName = 'Binding-Sender',
    [switch]$StartNow
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Explicit installation only. This script never changes the sender config,
# acquires elevated credentials, or registers a task for another user.
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runnerPath = Join-Path $PSScriptRoot 'Run-Sender.ps1'
if (-not (Test-Path -LiteralPath $runnerPath -PathType Leaf)) {
    throw 'Run-Sender.ps1 is missing; keep all scripts in the project scripts folder.'
}
$resolvedConfig = (Resolve-Path -LiteralPath $ConfigPath).ProviderPath
if (-not (Test-Path -LiteralPath $resolvedConfig -PathType Leaf)) {
    throw 'ConfigPath must refer to an existing paired sender.json file.'
}
$configuration = Get-Content -LiteralPath $resolvedConfig -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $configuration.PSObject.Properties['base_url'] -or -not $configuration.PSObject.Properties['token'] -or
    -not ($configuration.base_url -is [string]) -or -not ($configuration.token -is [string]) -or
    [string]::IsNullOrWhiteSpace($configuration.token)) {
    throw 'The sender config must contain a local base_url and an existing pairing token.'
}
$localUri = $null
if (-not [Uri]::TryCreate($configuration.base_url, [UriKind]::Absolute, [ref]$localUri) -or
    $configuration.base_url -ne $configuration.base_url.Trim() -or
    $localUri.Scheme -notin @('http', 'https') -or $localUri.Host -notin @('localhost', '127.0.0.1') -or
    $localUri.UserInfo -or $localUri.AbsolutePath -notin @('', '/') -or $localUri.Query -or $localUri.Fragment) {
    throw 'The sender base_url must refer to localhost or 127.0.0.1 without credentials or a URL suffix.'
}
$pythonCommand = Get-Command -Name $PythonPath -CommandType Application -ErrorAction Stop | Select-Object -First 1
$resolvedPython = $pythonCommand.Source
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    throw 'A task with this name already exists. Preserve it; uninstall it explicitly or choose another TaskName.'
}

function ConvertTo-SingleQuotedLiteral([string]$Value) {
    return "'" + $Value.Replace("'", "''") + "'"
}

# Task Scheduler arguments are a Windows command line. Encode a PowerShell
# invocation rather than concatenate unescaped paths or bearer-token values.
$command = '& ' + (ConvertTo-SingleQuotedLiteral $runnerPath) +
    ' -ConfigPath ' + (ConvertTo-SingleQuotedLiteral $resolvedConfig) +
    ' -PythonPath ' + (ConvertTo-SingleQuotedLiteral $resolvedPython) + '; exit $LASTEXITCODE'
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
$powershellPath = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$action = New-ScheduledTaskAction -Execute $powershellPath `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -EncodedCommand $encoded" `
    -WorkingDirectory $projectRoot
$currentUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
$principal = New-ScheduledTaskPrincipal -UserId $currentUser -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

if ($PSCmdlet.ShouldProcess($TaskName, 'Install a hidden current-user interactive logon sender task')) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Principal $principal -Settings $settings `
        -Description 'Binding desktop sender supervisor; current user logon, limited privilege, no stored Windows password.' | Out-Null
    if ($StartNow) {
        Start-ScheduledTask -TaskName $TaskName
    }
    [PSCustomObject]@{
        TaskName = $TaskName
        Started = [bool]$StartNow
        StatusFile = Join-Path (Split-Path -Parent $resolvedConfig) 'sender-supervisor-status.json'
        LogFile = Join-Path (Split-Path -Parent $resolvedConfig) 'sender-supervisor.log'
    }
}
