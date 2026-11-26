<#
.SYNOPSIS
  Runs INSIDE the test VM (as a scheduled task, SYSTEM). Executes the scripts the host drops into C:\driver-test\inbox and reports
  the result back through the Hyper-V data-exchange (KVP) channel. Installed by install-agent.ps1.

.DESCRIPTION
  Host -> guest: vm-run.ps1 copies  <id>.ps1  and then  <id>.go  into C:\driver-test\inbox (Copy-VMFile, no credentials needed).
  The .go marker is sent last so a half-copied script is never run.
  Guest -> host: values under HKLM\SOFTWARE\Microsoft\Virtual Machine\Guest become readable from the host as "guest exchange items":
      agent                 "ready <time>" heartbeat
      job_<id>_status       "running" | "done exit=<n> chunks=<k> timeout=<0|1>"
      job_<id>_cNNN         the tail of the job's output in 800-character pieces (a KVP value is limited to ~1000 characters)
  The full output is also kept in C:\driver-test\outbox\<id>.out / .err. Used scripts move to C:\driver-test\done so a reboot never
  re-runs them. Only an administrator in the guest can put files in the inbox (see install-agent.ps1).
#>
param([int]$JobTimeoutSec = 900)

$ErrorActionPreference = "Continue"
$root = "C:\driver-test"
$inbox = "$root\inbox"; $outbox = "$root\outbox"; $done = "$root\done"
foreach ($d in $inbox, $outbox, $done) { New-Item -ItemType Directory -Force $d | Out-Null }
$kvp = "HKLM:\SOFTWARE\Microsoft\Virtual Machine\Guest"
if (-not (Test-Path $kvp)) { New-Item -Path $kvp -Force | Out-Null }

function Publish([string]$Name, [string]$Value) {
    Set-ItemProperty -Path $kvp -Name $Name -Value $Value -Type String
}

function Read-Text([string]$Path) {
    if (Test-Path $Path) { return [IO.File]::ReadAllText($Path) } else { return "" }
}

function Invoke-Job([string]$Id, [string]$Script) {
    # Only one job's values are kept on the host side at a time.
    (Get-Item $kvp).Property | Where-Object { $_ -like "job_*" } | ForEach-Object { Remove-ItemProperty -Path $kvp -Name $_ -ErrorAction SilentlyContinue }
    Publish "job_${Id}_status" "running"
    $moved = Join-Path $done "$Id.ps1"
    Move-Item $Script $moved -Force
    $out = Join-Path $outbox "$Id.out"; $err = Join-Path $outbox "$Id.err"
    $timedOut = 0; $exit = -1
    try {
        $p = Start-Process powershell.exe -PassThru -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err `
            -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $moved
        $null = $p.Handle   # keeps the process handle so ExitCode is readable after exit
        if (-not $p.WaitForExit($JobTimeoutSec * 1000)) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue; $timedOut = 1 }
        else { $exit = $p.ExitCode }
    }
    catch { [IO.File]::WriteAllText($err, "agent error: $($_ | Out-String)") }
    $text = (Read-Text $out) + (Read-Text $err)
    $text = [regex]::Replace($text, "[^\x20-\x7E\r\n\t]", "?")
    if ($text.Length -gt 6400) { $text = "...(cut)`n" + $text.Substring($text.Length - 6400) }
    $n = 0
    for ($i = 0; $i -lt $text.Length; $i += 800) {
        Publish ("job_{0}_c{1:D3}" -f $Id, $n) $text.Substring($i, [Math]::Min(800, $text.Length - $i))
        $n++
    }
    Publish "job_${Id}_status" "done exit=$exit chunks=$n timeout=$timedOut"
}

$lastBeat = [datetime]::MinValue
while ($true) {
    foreach ($go in (Get-ChildItem $inbox -Filter *.go -ErrorAction SilentlyContinue | Sort-Object Name)) {
        $id = $go.BaseName
        Remove-Item $go.FullName -Force
        $script = Join-Path $inbox "$id.ps1"
        if (Test-Path $script) { Invoke-Job $id $script }
    }
    if (((Get-Date) - $lastBeat).TotalSeconds -ge 10) { Publish "agent" ("ready " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss")); $lastBeat = Get-Date }
    Start-Sleep -Seconds 2
}
