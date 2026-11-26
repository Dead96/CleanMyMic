<#
.SYNOPSIS
  Runs a script or command inside the test VM through the guest agent and prints its output. Needs Hyper-V rights on the host
  (elevated PowerShell or membership of "Hyper-V Administrators"); needs no guest account or password.

.EXAMPLE
  .\vm-run.ps1 -Status
  .\vm-run.ps1 -Command "Get-PnpDevice -Class MEDIA | ft -Auto"
  .\vm-run.ps1 -Script ..\tools\guest-setup.ps1 -ScriptArgs "-Step 2"   # not for a script that needs a reboot: it would be cut
  .\vm-run.ps1 -Push driver\stage\SimpleAudioSample.sys -Command "Get-Item C:\driver-test\SimpleAudioSample.sys"
#>
[CmdletBinding(DefaultParameterSetName = "Cmd")]
param(
    [Parameter(ParameterSetName = "Status")][switch]$Status,
    [Parameter(ParameterSetName = "Cmd")][string]$Command,
    [Parameter(ParameterSetName = "Cmd")][string]$Script,
    [Parameter(ParameterSetName = "Cmd")][string]$ScriptArgs = "",
    [Parameter(ParameterSetName = "Cmd")][string[]]$Push = @(),
    [Parameter(ParameterSetName = "Cmd")][int]$TimeoutSec = 300,
    [string]$Name = "CleanMyMic-DriverTest"
)

$ErrorActionPreference = "Stop"

function Get-GuestKvp([string]$VmName) {
    $vm = Get-CimInstance -Namespace root\virtualization\v2 -ClassName Msvm_ComputerSystem -Filter "ElementName='$VmName'"
    if (-not $vm) { throw "VM '$VmName' not found (are you elevated / in Hyper-V Administrators?)" }
    $kvp = Get-CimAssociatedInstance -InputObject $vm -ResultClassName Msvm_KvpExchangeComponent
    $h = @{}
    foreach ($x in @($kvp.GuestExchangeItems)) {
        if (-not $x) { continue }
        $props = ([xml]$x).INSTANCE.PROPERTY
        $n = ($props | Where-Object NAME -eq "Name").VALUE
        $v = ($props | Where-Object NAME -eq "Data").VALUE
        if ($v -is [System.Xml.XmlElement]) { $v = $v.InnerText }   # text with line breaks comes wrapped in CDATA
        if ($n) { $h[$n] = [string]$v }
    }
    $h
}

if ($Status) {
    $vm = Get-VM -Name $Name
    Write-Host "VM state: $($vm.State)"
    $k = Get-GuestKvp $Name
    if ($k["agent"]) { Write-Host "Agent: $($k['agent'])  (host time now: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))" }
    else { Write-Host "Agent: no heartbeat (not installed, VM off, or not yet booted)" }
    return
}

if (-not $Command -and -not $Script) { throw "Give -Command or -Script (or -Status)." }
if ((Get-VM -Name $Name).State -ne "Running") { throw "The VM is not running." }

foreach ($p in $Push) {
    $f = Get-Item $p
    Copy-VMFile -VMName $Name -SourcePath $f.FullName -DestinationPath "C:\driver-test\$($f.Name)" -FileSource Host -CreateFullPath -Force
    Write-Host "pushed $($f.Name)"
}

$id = Get-Date -Format "yyyyMMddHHmmssfff"
$tmp = Join-Path $env:TEMP "vmjob-$id"
New-Item -ItemType Directory $tmp | Out-Null
$jobFile = Join-Path $tmp "$id.ps1"
if ($Script) {
    $body = if ($ScriptArgs) { "& 'C:\driver-test\inbox\$id.payload.ps1' $ScriptArgs" } else { "& 'C:\driver-test\inbox\$id.payload.ps1'" }
    $payload = Join-Path $tmp "$id.payload.ps1"
    Copy-Item $Script $payload
    Set-Content $jobFile $body -Encoding UTF8
    Copy-VMFile -VMName $Name -SourcePath $payload -DestinationPath "C:\driver-test\inbox\$id.payload.ps1" -FileSource Host -CreateFullPath -Force
}
else {
    Set-Content $jobFile $Command -Encoding UTF8
}
Copy-VMFile -VMName $Name -SourcePath $jobFile -DestinationPath "C:\driver-test\inbox\$id.ps1" -FileSource Host -CreateFullPath -Force
$go = Join-Path $tmp "$id.go"
Set-Content $go "go" -Encoding ASCII
Copy-VMFile -VMName $Name -SourcePath $go -DestinationPath "C:\driver-test\inbox\$id.go" -FileSource Host -CreateFullPath -Force
Remove-Item $tmp -Recurse -Force

$deadline = (Get-Date).AddSeconds($TimeoutSec + 60)
$statusKey = "job_${id}_status"
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 2
    $k = Get-GuestKvp $Name
    if ($k[$statusKey] -like "done*") {
        $out = ($k.Keys | Where-Object { $_ -like "job_${id}_c*" } | Sort-Object | ForEach-Object { $k[$_] }) -join ""
        Write-Host $out
        Write-Host "--- $($k[$statusKey])"
        if ($k[$statusKey] -match "exit=(-?\d+)") { exit [int]$Matches[1] } else { exit 1 }
    }
}
throw "No result after $($TimeoutSec + 60) s. Is the agent installed and running? Try: vm-run.ps1 -Status"
