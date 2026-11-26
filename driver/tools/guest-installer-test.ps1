<#
.SYNOPSIS
  Runs INSIDE the test VM (through the agent, i.e. as SYSTEM): silent install of the CleanMyMic installer as the logged-on user,
  launch, checks, uninstall. Used to test the installer on a machine without Python or any dev tools.

.DESCRIPTION
  The agent is SYSTEM, but the installer is per-user, so every step that must happen "as the user" runs as a one-shot scheduled task
  with the interactive logon type of the user who is signed in at the VM console (no password involved; needs a signed-in user).
  Run it from the host:  vm-run.ps1 -Push build\installer\CleanMyMic-Setup-0.1.0.exe -Script guest-installer-test.ps1
#>
param([string]$Installer = "C:\driver-test\CleanMyMic-Setup-0.1.0.exe", [int]$RunSeconds = 25, [switch]$DeleteUserData)

$ErrorActionPreference = "Continue"
$user = (Get-CimInstance Win32_ComputerSystem).UserName
if (-not $user) {
    # A disconnected session (the VM window was closed) has no "console user" but still runs the user's explorer.exe.
    $ex = Get-CimInstance Win32_Process -Filter "Name='explorer.exe'" | Select-Object -First 1
    if ($ex) { $o = Invoke-CimMethod -InputObject $ex -MethodName GetOwner; $user = "$($o.Domain)\$($o.User)" }
}
if (-not $user -or $user -eq "\") { "FAIL: nobody is signed in in the VM"; exit 2 }
$short = $user.Split('\')[-1]
$sid = (New-Object System.Security.Principal.NTAccount($user)).Translate([System.Security.Principal.SecurityIdentifier]).Value
$prof = "C:\Users\$short"
"user: $user  profile: $prof"

function Invoke-AsUser([string]$Exe, [string]$Arguments, [int]$TimeoutSec = 180, [switch]$NoWait) {
    $name = "cmm-test-" + [guid]::NewGuid().ToString("N").Substring(0, 6)
    $a = if ($Arguments) { New-ScheduledTaskAction -Execute $Exe -Argument $Arguments } else { New-ScheduledTaskAction -Execute $Exe }
    $p = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $name -Action $a -Principal $p -Settings $s | Out-Null
    Start-ScheduledTask -TaskName $name
    if ($NoWait) { Start-Sleep 2; Unregister-ScheduledTask -TaskName $name -Confirm:$false; return $null }
    $end = (Get-Date).AddSeconds($TimeoutSec)
    do { Start-Sleep 2; $st = (Get-ScheduledTask -TaskName $name).State } while ($st -eq 'Running' -and (Get-Date) -lt $end)
    $res = (Get-ScheduledTaskInfo -TaskName $name).LastTaskResult
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    return $res
}

function Find-App { Get-ChildItem "$prof\AppData\Local\Programs" -Filter CleanMyMic.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 }

"--- python on this machine: " + $(if (Get-Command python -ErrorAction SilentlyContinue) { "YES (not a clean test)" } else { "none (good)" })
"--- installing (silent)"
$r = Invoke-AsUser $Installer "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=C:\driver-test\install.log"
"installer exit code: $r"
$app = Find-App
if (-not $app) { "FAIL: CleanMyMic.exe not found after install"; Get-Content C:\driver-test\install.log -Tail 15 -ErrorAction SilentlyContinue; exit 3 }
"installed: $($app.FullName)"
"size of the install folder: {0:N0} MB" -f ((Get-ChildItem $app.DirectoryName -Recurse -File | Measure-Object Length -Sum).Sum / 1MB)
"uninstall entry (HKCU of the user): " + [bool](Get-ChildItem "Registry::HKEY_USERS\$sid\Software\Microsoft\Windows\CurrentVersion\Uninstall" -ErrorAction SilentlyContinue | Where-Object { (Get-ItemProperty $_.PSPath).DisplayName -like "*CleanMyMic*" })
$run = Get-ItemProperty "Registry::HKEY_USERS\$sid\Software\Microsoft\Windows\CurrentVersion\Run" -ErrorAction SilentlyContinue
"start-with-Windows entry: " + [bool]($run.PSObject.Properties | Where-Object { $_.Name -like "*CleanMyMic*" })
"start menu shortcut: " + [bool](Get-ChildItem "$prof\AppData\Roaming\Microsoft\Windows\Start Menu\Programs" -Recurse -Filter "CleanMyMic*.lnk" -ErrorAction SilentlyContinue)

"--- launching the app as the user for $RunSeconds s"
Invoke-AsUser $app.FullName "" -NoWait | Out-Null
Start-Sleep $RunSeconds
$procs = Get-Process CleanMyMic -ErrorAction SilentlyContinue
if ($procs) { "RUNNING: " + (($procs | ForEach-Object { "pid $($_.Id) session $($_.SessionId) window '$($_.MainWindowTitle)'" }) -join "; ") } else { "FAIL: the app is not running after $RunSeconds s (crashed or exited)" }
$data = "$prof\AppData\Roaming\CleanMyMic"
"app data folder: " + $(if (Test-Path $data) { (Get-ChildItem $data -Recurse -File | ForEach-Object { "$($_.Name) ($($_.Length) B)" }) -join ", " } else { "missing" })
Get-WinEvent -FilterHashtable @{LogName = 'Application'; StartTime = (Get-Date).AddMinutes(-3)} -ErrorAction SilentlyContinue |
    Where-Object { $_.ProviderName -in 'Application Error', '.NET Runtime', 'Windows Error Reporting' -and $_.Message -match 'CleanMyMic' } |
    Select-Object -First 2 | ForEach-Object { "CRASH EVENT: " + $_.Message.Substring(0, [Math]::Min(300, $_.Message.Length)) }

"--- uninstalling"
Get-Process CleanMyMic -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 2
$unins = Get-ChildItem $app.DirectoryName -Filter "unins*.exe" | Select-Object -First 1
if ($unins) {
    $uargs = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART" + $(if ($DeleteUserData) { " /DELETEUSERDATA" } else { "" })
    "uninstall arguments: $uargs"
    $u = Invoke-AsUser $unins.FullName $uargs
    Start-Sleep 3
    "uninstaller exit code: $u; install folder still there: $(Test-Path $app.DirectoryName); app data kept: $(Test-Path $data)"
} else { "no uninstaller found" }
