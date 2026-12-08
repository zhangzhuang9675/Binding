[CmdletBinding()]
param(
    [string]$PythonPath = $env:BINDING_PYTHON,
    [string]$DataDir = 'data',
    [ValidateRange(1, 65535)][int]$Port = 18679,
    [ValidateSet('127.0.0.1', '0.0.0.0')][string]$BindAddress = '127.0.0.1',
    [switch]$Check,
    [switch]$SkipSender,
    [switch]$SkipXiaohongshuBrowser,
    [string]$SenderConfig,
    [string]$XiaohongshuProfileDir = 'data/sender/xhs-profile',
    [ValidateRange(1024, 65535)][int]$XiaohongshuPort = 18781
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
if ([string]::IsNullOrWhiteSpace($SenderConfig)) {
    $SenderConfig = Join-Path $dataPath 'sender\sender.json'
} elseif (-not [IO.Path]::IsPathRooted($SenderConfig)) {
    $SenderConfig = Join-Path $projectRoot $SenderConfig
}
$senderConfigPath = [IO.Path]::GetFullPath($SenderConfig)
if ([IO.Path]::IsPathRooted($XiaohongshuProfileDir)) {
    $xhsProfilePath = [IO.Path]::GetFullPath($XiaohongshuProfileDir)
} else {
    $xhsProfilePath = [IO.Path]::GetFullPath((Join-Path $projectRoot $XiaohongshuProfileDir))
}
$fullRepository = Test-Path -LiteralPath (Join-Path $projectRoot 'film_share\\bundle.py') -PathType Leaf

function Test-TcpPort([string]$Address, [int]$TargetPort) {
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $async = $client.BeginConnect($Address, $TargetPort, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne(500)) {
            return $false
        }
        $client.EndConnect($async)
        return $true
    } catch [Net.Sockets.SocketException] {
        return $false
    } catch [System.TimeoutException] {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Test-BindingHealth([string]$Address, [int]$TargetPort) {
    if ($Address -eq '0.0.0.0') {
        $healthAddress = '127.0.0.1'
    } else {
        $healthAddress = $Address
    }
    try {
        $response = Invoke-RestMethod -Uri "http://$healthAddress`:$TargetPort/api/health/live" -Method Get -TimeoutSec 2
        return ($response.ok -eq $true)
    } catch {
        return $false
    }
}

function Test-XiaohongshuBrowser([int]$TargetPort) {
    try {
        $response = Invoke-RestMethod -Uri "http://127.0.0.1`:$TargetPort/json/version" -Method Get -TimeoutSec 2
        return ($response.Browser -is [string] -and $response.Browser.Length -gt 0)
    } catch {
        return $false
    }
}

function Test-ProcessCommand([string]$Pattern, [string]$RequiredText) {
    try {
        $processes = Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
            $_.CommandLine -and $_.CommandLine -match $Pattern -and
            $_.CommandLine.IndexOf($RequiredText, [StringComparison]::OrdinalIgnoreCase) -ge 0
        }
        return $null -ne $processes
    } catch {
        # The project supervisor also enforces a single-instance lock.
        return $false
    }
}

function Quote-ProcessArgument([string]$Value) {
    # Windows paths cannot contain a double quote. Preserve spaces when
    # Start-Process joins its ArgumentList into one command line.
    return '"' + $Value + '"'
}

function Read-SenderConfig([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $null
    }
    try {
        $config = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $config.PSObject.Properties['base_url'] -or -not $config.PSObject.Properties['token'] -or
            [string]::IsNullOrWhiteSpace([string]$config.base_url) -or [string]::IsNullOrWhiteSpace([string]$config.token)) {
            Write-Warning "已找到 $Path，但配置缺少 base_url 或配对令牌，跳过小红书专用浏览器。"
            return $null
        }
        return $config
    } catch {
        Write-Warning "已找到 $Path，但配置不是有效 JSON，跳过小红书专用浏览器。"
        return $null
    }
}

function Start-BindingSupervisorIfNeeded([string]$Address, [int]$TargetPort, [string]$Data, [string]$Python, [string]$Root) {
    if (Test-ProcessCommand 'film_share\.binding_supervisor' $Data) {
        Write-Host 'Binding 已在运行，沿用本次项目启动时的执行端设置。'
        return
    }
    $arguments = @('-m', 'film_share.binding_supervisor', '--host', $Address,
        '--port', $TargetPort, '--data-dir', (Quote-ProcessArgument $Data),
        '--python-path', (Quote-ProcessArgument $Python))
    Start-Process -FilePath $Python -ArgumentList $arguments -WorkingDirectory $Root -WindowStyle Hidden | Out-Null
    Write-Host "Binding 网页监督进程已启动，状态和日志保存在 $Data。"
}

function Start-XiaohongshuBrowserIfConfigured([string]$ConfigPath, [string]$Profile, [int]$TargetPort, [string]$Python, [string]$Root) {
    $config = Read-SenderConfig $ConfigPath
    if ($null -eq $config) {
        return
    }
    $xhs = $config.PSObject.Properties['xiaohongshu']
    if ($null -eq $xhs -or $null -eq $xhs.Value -or $xhs.Value -isnot [pscustomobject]) {
        Write-Host 'sender.json 未配置小红书执行端，跳过专用浏览器。'
        return
    }
    if (Test-XiaohongshuBrowser $TargetPort) {
        Write-Host "小红书专用浏览器已在 CDP 端口 $TargetPort 运行，跳过重复启动。"
        return
    }
    if (Test-TcpPort '127.0.0.1' $TargetPort) {
        throw "小红书 CDP 端口 $TargetPort 已被其他服务占用，未启动浏览器。"
    }
    Start-Process -FilePath $Python -ArgumentList @('-m', 'film_share.xiaohongshu_browser', '--profile-dir', (Quote-ProcessArgument $Profile), '--port', $TargetPort) -WorkingDirectory $Root -WindowStyle Normal | Out-Null
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline -and -not (Test-XiaohongshuBrowser $TargetPort)) {
        Start-Sleep -Milliseconds 250
    }
    if (Test-XiaohongshuBrowser $TargetPort) {
        Write-Host "小红书专用浏览器已启动，CDP 端口 $TargetPort。登录状态使用 $Profile。"
    } else {
        Write-Warning "已启动小红书专用浏览器，但 CDP 端口 $TargetPort 尚未就绪，请检查 Chrome 窗口。"
    }
}

$previousSenderAutostart = $env:BINDING_SENDER_AUTOSTART
$previousSenderConfig = $env:BINDING_SENDER_CONFIG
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
        $env:BINDING_SENDER_AUTOSTART = if ($SkipSender) { '0' } else { '1' }
        $env:BINDING_SENDER_CONFIG = $senderConfigPath
        if (-not $fullRepository) {
            # Keep the launcher fixture-friendly for source copies that only
            # carry a minimal __main__.py. The real repository uses the
            # idempotent multi-process path below.
            & $pythonExecutable -m film_share start --host $BindAddress --port $Port --data-dir $dataPath
            $bindingExitCode = $LASTEXITCODE
        } else {
            $bindingRunning = Test-BindingHealth $BindAddress $Port
            $portProbeAddress = $BindAddress
            if ($BindAddress -eq '0.0.0.0') {
                $portProbeAddress = '127.0.0.1'
            }
            if (-not $bindingRunning -and (Test-TcpPort $portProbeAddress $Port)) {
                throw "网页端口 $Port 已被其他服务占用，未启动 Binding。"
            }
            if (-not $bindingRunning) {
                Start-BindingSupervisorIfNeeded $BindAddress $Port $dataPath $pythonExecutable $projectRoot
                $deadline = (Get-Date).AddSeconds(30)
                while ((Get-Date) -lt $deadline -and -not (Test-BindingHealth $BindAddress $Port)) {
                    Start-Sleep -Milliseconds 250
                }
                if (-not (Test-BindingHealth $BindAddress $Port)) {
                    throw "Binding 网页端口 $Port 未在 30 秒内就绪。"
                }
                Write-Host "Binding 网页已启动，端口 $Port。"
            } else {
                Write-Host "Binding 网页已在端口 $Port 运行，跳过重复启动。"
                Start-BindingSupervisorIfNeeded $BindAddress $Port $dataPath $pythonExecutable $projectRoot
            }
            if (-not $SkipXiaohongshuBrowser) {
                Start-XiaohongshuBrowserIfConfigured $senderConfigPath $xhsProfilePath $XiaohongshuPort $pythonExecutable $projectRoot
            }
            Write-Host 'Binding 一体化启动完成。'
            $bindingExitCode = 0
        }
    }
} finally {
    $env:BINDING_SENDER_AUTOSTART = $previousSenderAutostart
    $env:BINDING_SENDER_CONFIG = $previousSenderConfig
    Pop-Location
}
exit $bindingExitCode
