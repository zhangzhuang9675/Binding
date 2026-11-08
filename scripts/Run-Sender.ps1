[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ConfigPath,
    [Parameter(Mandatory = $true)][string]$PythonPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$resolvedConfig = (Resolve-Path -LiteralPath $ConfigPath).ProviderPath
Push-Location -LiteralPath $projectRoot
try {
    # The task's PowerShell window is hidden; the supervisor also creates its
    # child without a console window. QQ still uses the logged-in desktop.
    & $PythonPath -m film_share.sender_supervisor --config $resolvedConfig
    $senderExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $senderExitCode
