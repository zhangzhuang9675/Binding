[CmdletBinding()]
param(
    [string]$PythonPath = $env:BINDING_PYTHON,
    [string]$DataDir = 'data',
    [ValidateRange(1, 65535)][int]$Port = 18679,
    [ValidateSet('127.0.0.1', '0.0.0.0')][string]$BindAddress = '127.0.0.1',
    [switch]$Check
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    $PythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
}
if (-not [IO.Path]::IsPathRooted($PythonPath)) {
    $localPython = Join-Path $projectRoot $PythonPath
    if (Test-Path -LiteralPath $localPython -PathType Leaf) {
        $PythonPath = $localPython
    }
}
$pythonCommand = Get-Command -Name $PythonPath -CommandType Application -ErrorAction SilentlyContinue
if (-not $pythonCommand) {
    throw 'Python not found. Create .venv and install requirements-engine.txt, or pass -PythonPath / set BINDING_PYTHON.'
}
$pythonExecutable = $pythonCommand.Source
if ([IO.Path]::IsPathRooted($DataDir)) {
    $dataPath = [IO.Path]::GetFullPath($DataDir)
} else {
    $dataPath = [IO.Path]::GetFullPath((Join-Path $projectRoot $DataDir))
}

Push-Location -LiteralPath $projectRoot
try {
    & $pythonExecutable -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"; import flask, apscheduler, requests, treelib, natsort, cachetools, rsa, tzdata'
    if ($LASTEXITCODE -ne 0) {
        throw 'Engine dependencies unavailable. Use this Python to install requirements-engine.txt before starting Binding.'
    }
    Write-Host 'Binding mode: integrated (web + built-in transfer engine)'
    Write-Host "Web: http://localhost:$Port"
    Write-Host "Data: $dataPath"
    if ($Check) {
        # Keep the launcher fixture-friendly for source copies that only carry
        # the script; the real repository always has the bundle module.
        if (Test-Path -LiteralPath (Join-Path $projectRoot 'film_share\bundle.py') -PathType Leaf) {
            & $pythonExecutable -c 'import sys; from film_share.bundle import check_startup_ports; check_startup_ports(sys.argv[1], int(sys.argv[2]))' $BindAddress $Port
            if ($LASTEXITCODE -ne 0) {
                throw "Port check failed. Web port $Port and private engine port 18780 must both be available."
            }
        }
        Write-Host 'Environment check passed. No service was started.'
        $bindingExitCode = 0
    } else {
        & $pythonExecutable -m film_share start --host $BindAddress --port $Port --data-dir $dataPath
        $bindingExitCode = $LASTEXITCODE
    }
} finally {
    Pop-Location
}
exit $bindingExitCode
