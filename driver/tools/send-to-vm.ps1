<#
.SYNOPSIS
  Copies the staged driver package and the guest scripts into the test VM (C:\driver-test). Run from an ELEVATED PowerShell on the host.

.DESCRIPTION
  Uses Hyper-V "Guest Service Interface" (enabled by create-test-vm.ps1 -Phase 2), so no account or password is needed.
  The guest must be running. Stage first: driver\stage must hold the .sys/.inf/.cat, devcon.exe and WDKTestCert.cer.
#>
param([string]$Name = "CleanMyMic-DriverTest")

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$stage = Join-Path (Split-Path -Parent $here) "stage"
$files = @(Get-ChildItem $stage -File) + @("guest-setup.ps1", "guest-agent.ps1", "install-agent.ps1" | ForEach-Object { Get-Item (Join-Path $here $_) })
if (-not (Get-ChildItem $stage -Filter *.sys)) { throw "driver\stage is empty: build the driver and stage it first." }
foreach ($f in $files) {
    Copy-VMFile -VMName $Name -SourcePath $f.FullName -DestinationPath "C:\driver-test\$($f.Name)" -FileSource Host -CreateFullPath -Force
    Write-Host "sent $($f.Name)"
}
Write-Host "Done. In the guest, open an elevated PowerShell and run:  Set-ExecutionPolicy -Scope Process Bypass; C:\driver-test\guest-setup.ps1 -Step 1"
