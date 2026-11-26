# Records a system-wide ETW trace (WPR: GeneralProfile + Audio glitches) while the silent engine workload runs.
# MUST be run from an ELEVATED PowerShell (Run as administrator):
#   powershell -NoProfile -ExecutionPolicy Bypass -File "<repo>\tools\etw_audio_trace.ps1"
# Output (git-ignored): <repo>\data\trace\audio_gaps.etl, workload.log
# Privacy: a system-wide trace lists process names, command lines and file paths of everything that ran during the
# recording. It stays on this PC; do not share it. The workload only renders digital silence to CABLE Input.
param([int]$Seconds = 30, [string]$Scenario = "eng_p128")

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root "data\trace"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { Write-Error "Run this script from an elevated (administrator) PowerShell."; exit 1 }

New-Item -ItemType Directory -Force $out | Out-Null
$etl = Join-Path $out "audio_gaps.etl"
$log = Join-Path $out "workload.log"
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Error "Missing $py (run 'uv sync' first)"; exit 1 }

wpr -cancel 2>$null | Out-Null
Write-Host "Starting WPR (GeneralProfile + Audio, file mode)..."
wpr -start GeneralProfile -start Audio -filemode
if ($LASTEXITCODE -ne 0) { Write-Error "wpr -start failed"; exit 1 }
try {
    Write-Host "Running silent workload ($Scenario, $Seconds s)..."
    & $py (Join-Path $root "tools\gap_probe.py") $Seconds $Scenario 2>&1 | Tee-Object -FilePath $log
}
finally {
    Write-Host "Stopping WPR, writing $etl (this can take a minute)..."
    wpr -stop $etl "CleanMyMic audio gaps"
}
Write-Host "Done. Trace: $etl"
