<#
.SYNOPSIS
  Creates the throw-away Hyper-V VM used to test the CleanMyMic virtual-microphone driver. Run from an ELEVATED PowerShell.

.DESCRIPTION
  Phase 1: creates a Generation 2 VM with a virtual TPM (Windows 11 setup needs one), attaches the ISO and starts it.
           Install Windows in it, create a throw-away local account, then shut the guest down.
  Phase 2: turns Secure Boot off (a test-signed driver cannot load with it on), enables Guest Services (file copy from the host)
           and takes a checkpoint named "clean-windows". Boot the guest afterwards and run, inside it, from an elevated prompt:
               bcdedit /set testsigning on
           then reboot the guest and take the checkpoint "testsigning-on".

  Nothing here touches the host's own boot configuration: test signing is enabled only inside the guest.

.EXAMPLE
  .\create-test-vm.ps1 -Phase 1 -IsoPath D:\iso\Win11.iso
  .\create-test-vm.ps1 -Phase 2
#>
param(
    [Parameter(Mandatory)][ValidateSet(1, 2)][int]$Phase,
    [string]$IsoPath,
    [string]$Name = "CleanMyMic-DriverTest",
    [string]$VmRoot = "C:\HyperV\CleanMyMic",
    [int]$MemoryGB = 4,
    [int]$Cpus = 4,
    [int]$DiskGB = 60
)

$ErrorActionPreference = "Stop"
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell (Hyper-V cmdlets need it)."
}

if ($Phase -eq 1) {
    if (-not $IsoPath -or -not (Test-Path $IsoPath)) { throw "Give the path of a Windows 11 ISO with -IsoPath." }
    if (Get-VM -Name $Name -ErrorAction SilentlyContinue) { throw "A VM named $Name already exists." }
    New-Item -ItemType Directory -Force $VmRoot | Out-Null
    $switch = (Get-VMSwitch -Name "Default Switch" -ErrorAction SilentlyContinue)
    $vhd = Join-Path $VmRoot "$Name.vhdx"
    New-VHD -Path $vhd -SizeBytes ($DiskGB * 1GB) -Dynamic | Out-Null
    $vm = New-VM -Name $Name -Generation 2 -MemoryStartupBytes ($MemoryGB * 1GB) -VHDPath $vhd -Path $VmRoot
    Set-VMProcessor -VM $vm -Count $Cpus
    Set-VMMemory -VM $vm -DynamicMemoryEnabled $false
    if ($switch) { Connect-VMNetworkAdapter -VMName $Name -SwitchName $switch.Name }
    Set-VMKeyProtector -VMName $Name -NewLocalKeyProtector
    Enable-VMTPM -VMName $Name
    Add-VMDvdDrive -VMName $Name -Path $IsoPath
    $dvd = Get-VMDvdDrive -VMName $Name
    Set-VMFirmware -VMName $Name -FirstBootDevice $dvd
    Start-VM -Name $Name
    vmconnect.exe localhost $Name
    Write-Host "VM started. Press a key in the VM window when it says 'Press any key to boot from CD or DVD'."
    Write-Host "Install Windows 11, create a throw-away local account, shut the guest down, then run -Phase 2."
}
else {
    $vm = Get-VM -Name $Name
    if ($vm.State -ne "Off") { throw "Shut the guest down first (state is $($vm.State))." }
    Get-VMDvdDrive -VMName $Name | Remove-VMDvdDrive
    Set-VMFirmware -VMName $Name -EnableSecureBoot Off
    Enable-VMIntegrationService -VMName $Name -Name "Guest Service Interface"
    Checkpoint-VM -Name $Name -SnapshotName "clean-windows"
    Write-Host "Secure Boot off, Guest Services on, checkpoint 'clean-windows' taken."
    Write-Host "Next: start the guest, run 'bcdedit /set testsigning on' in an elevated prompt inside it, reboot it, then"
    Write-Host "      Checkpoint-VM -Name $Name -SnapshotName testsigning-on"
}
