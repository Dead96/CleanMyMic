<#
.SYNOPSIS
  Runs INSIDE the test VM, in an elevated PowerShell. Prepares the guest for the test-signed driver and installs it.

.DESCRIPTION
  Step 1: trusts the test certificate (Root + TrustedPublisher) and turns test signing on. Reboot the guest afterwards.
  Step 2: installs the driver as a root-enumerated device (devcon, hardware id ROOT\SimpleAudioSample) and lists the audio endpoints.
  Step 3: removes it again (devcon remove), for a clean retry.
  Take a Hyper-V checkpoint before step 2 on the host: a bad driver is then a rollback, not a reinstall.
#>
param([Parameter(Mandatory)][ValidateSet(1, 2, 3)][int]$Step)

$ErrorActionPreference = "Stop"
$dir = "C:\driver-test"
$hwid = "ROOT\SimpleAudioSample"

switch ($Step) {
    1 {
        certutil -addstore -f Root "$dir\WDKTestCert.cer" | Out-Null
        certutil -addstore -f TrustedPublisher "$dir\WDKTestCert.cer" | Out-Null
        bcdedit /set testsigning on
        Write-Host "Test signing is on (it shows as 'Test Mode' on the desktop after the reboot). Reboot now:  Restart-Computer"
    }
    2 {
        if (((bcdedit /enum '{current}') | Out-String) -notmatch "testsigning\s+Yes") { throw "Test signing is not on: run -Step 1 and reboot first." }
        & "$dir\devcon.exe" install "$dir\SimpleAudioSample.inf" $hwid
        Start-Sleep -Seconds 3
        Write-Host "`nAudio endpoints now present:"
        Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue | Select-Object Status, FriendlyName | Format-Table -AutoSize
        Get-PnpDevice -Class MEDIA | Where-Object InstanceId -like "ROOT*" | Select-Object Status, FriendlyName, InstanceId | Format-Table -AutoSize
    }
    3 {
        & "$dir\devcon.exe" remove $hwid
    }
}
