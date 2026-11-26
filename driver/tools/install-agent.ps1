<#
.SYNOPSIS
  Runs INSIDE the test VM, once, in an elevated PowerShell. Installs the "CleanMyMicAgent" scheduled task (SYSTEM, at startup).

.DESCRIPTION
  The agent (guest-agent.ps1) runs the scripts the host copies into C:\driver-test\inbox and sends the output back to the host.
  This is a standing rule that executes whatever lands in that folder, so install it ONLY in the throw-away test VM.
  The inbox and agent folders are locked to SYSTEM and Administrators, so an ordinary guest user cannot feed it scripts.
  Remove it again with:  install-agent.ps1 -Remove
#>
param([switch]$Remove)

$ErrorActionPreference = "Stop"
$root = "C:\driver-test"
$task = "CleanMyMicAgent"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell."
}

if ($Remove) {
    Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object CommandLine -like "*agent\agent.ps1*" |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Write-Host "Agent removed."
    return
}

$agentDir = "$root\agent"
foreach ($d in $agentDir, "$root\inbox", "$root\outbox", "$root\done") {
    New-Item -ItemType Directory -Force $d | Out-Null
    icacls $d /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" | Out-Null
}
Copy-Item (Join-Path $here "guest-agent.ps1") "$agentDir\agent.ps1" -Force

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$agentDir\agent.ps1`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $task
Start-Sleep -Seconds 4
Write-Host "Agent installed and started (task '$task'). State: $((Get-ScheduledTask -TaskName $task).State)"
Write-Host "On the host: driver\tools\vm-run.ps1 -Status"
