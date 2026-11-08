[CmdletBinding(SupportsShouldProcess = $true)]
param([string]$TaskName = 'Binding-Sender')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Output 'The sender autostart task is not installed.'
    return
}
if ($PSCmdlet.ShouldProcess($TaskName, 'Stop and remove the sender autostart task')) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output 'The autostart task was removed. Sender configuration, outcome journal, health status, and logs were retained.'
}
