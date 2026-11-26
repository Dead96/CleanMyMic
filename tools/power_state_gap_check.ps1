# Silent render-gap check that records the power state it ran in (battery vs AC, overlay, timer resolution).
# Usage (normal, non-elevated PowerShell):  powershell -NoProfile -File tools\power_state_gap_check.ps1 [-Seconds 30] [-Reps 3]
# Renders only digital silence to CABLE Input (no sound). Compare the output of a run on battery with one on AC.
param([int]$Seconds = 30, [int]$Reps = 3)

$sc = "$env:APPDATA\Python\Python312\Scripts"
$env:Path = "$sc;$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location (Split-Path -Parent $PSScriptRoot)

$bat = Get-CimInstance Win32_Battery
$onAc = ($bat.BatteryStatus -ne 1)
$k = 'HKLM:\SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes'
$ov = if ($onAc) { (Get-ItemProperty $k).ActiveOverlayAcPowerScheme } else { (Get-ItemProperty $k).ActiveOverlayDcPowerScheme }
Add-Type -Namespace N -Name T -MemberDefinition '[System.Runtime.InteropServices.DllImport("ntdll.dll")] public static extern int NtQueryTimerResolution(out uint min, out uint max, out uint cur);'
$a = 0; $b = 0; $c = 0; [N.T]::NtQueryTimerResolution([ref]$a, [ref]$b, [ref]$c) | Out-Null
"##### POWER STATE: {0} | battery {1}% | active overlay {2} | timer resolution {3} ms | {4}" -f $(if ($onAc) { "AC" } else { "BATTERY" }), $bat.EstimatedChargeRemaining, $ov, ($c / 10000), (Get-Date -Format "yyyy-MM-dd HH:mm:ss")

"--- safety: capturers on CABLE Output"
python -m uv run --with psutil python -W ignore tools/who_uses_cable_output.py 2>&1 | Where-Object { $_ -match 'ACTIVE|No active' }

for ($i = 1; $i -le $Reps; $i++) {
    "=== repetition $i"
    python -m uv run python tools/gap_probe.py $Seconds timer_boost cable_boost eng_p128 2>&1 |
        Where-Object { $_ -notmatch '^   \[' }
}
