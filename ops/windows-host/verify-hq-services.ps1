<#
.SYNOPSIS
  Read-only status of the HQ 24/7 host services. Changes nothing.

.DESCRIPTION
  Prints, for HQ-dashboard / HQ-daily-healthcheck / HQ-weekly-check:
    registered?, state, enabled, last run time, last result (decoded),
    next run time, missed runs, and whether the action points at THIS
    repo's run_hidden.vbs + hq-*.cmd.
  Then: the run stamps in %USERPROFILE%\.hq\runs\*.json (written by
  ops\workers\stamp.py, including the Claude App workers), the log files
  (size and time only - contents are not printed), whether something
  listens on TCP 8123 and answers HTTP, and `tailscale serve status`.

  Exit code: 0 = all three tasks registered + enabled and 8123 listening;
             1 = something to look at (the WARN lines say what).

  Pure ASCII on purpose (Windows PowerShell 5.1 reads BOM-less files as
  ANSI). Works in Windows PowerShell 5.1 and PowerShell 7.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File ops\windows-host\verify-hq-services.ps1
#>
[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Continue'

$HostDir  = $PSScriptRoot
$HqRoot   = (Resolve-Path -LiteralPath (Join-Path $HostDir '..\..')).Path
$Vbs      = Join-Path $HostDir 'run_hidden.vbs'
$StateDir = Join-Path $env:USERPROFILE '.hq'
if ($env:HQ_STATE_DIR) { $StateDir = $env:HQ_STATE_DIR }
$Port     = 8123
$Expected = [ordered]@{
    'HQ-dashboard'         = 'hq-dashboard.cmd'
    'HQ-daily-healthcheck' = 'hq-healthcheck.cmd'
    'HQ-weekly-check'      = 'hq-weekly.cmd'
}
$script:Warnings = 0

function Write-Warn([string]$Text) {
    $script:Warnings++
    Write-Host ('  WARN ' + $Text) -ForegroundColor Yellow
}

function Format-Result([string]$TaskName, $Code) {
    if ($null -eq $Code) { return '(unknown)' }
    $u = [uint32]([int64]$Code -band 0xFFFFFFFF)
    $hex = '0x{0:X8}' -f $u
    $meaning = switch ($u) {
        0          { 'OK' }
        1          { 'error (exit 1)' }
        2          { if ($TaskName -eq 'HQ-daily-healthcheck') { 'anomalies found, health book written (not a failure)' } else { 'error (exit 2)' } }
        3          { 'hq-*.cmd could not cd to the hq repo' }
        4          { 'weekly.py: scan failed / bad args' }
        9009       { 'command not found (python?)' }
        0x00041300 { 'ready' }
        0x00041301 { 'running now' }
        0x00041303 { 'has not run yet' }
        0x00041306 { 'terminated by user/stop' }
        0x8004131F { 'an instance was already running (IgnoreNew)' }
        0x800710E0 { 'refused: operator or administrator declined' }
        0x80070002 { 'file not found' }
        0xC000013A { 'killed (Ctrl+C / stop / time limit)' }
        default    { '' }
    }
    if ($meaning) { return "$Code ($hex, $meaning)" }
    return "$Code ($hex)"
}

function Format-Time($T) {
    if ($null -eq $T) { return '(none)' }
    $d = [datetime]$T
    if ($d.Year -lt 2000) { return '(never)' }
    return $d.ToString('yyyy-MM-dd HH:mm:ss')
}

Write-Host "== HQ services on $env:COMPUTERNAME ($([Security.Principal.WindowsIdentity]::GetCurrent().Name)) - $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')"
Write-Host "   hq repo: $HqRoot"
Write-Host "   state  : $StateDir"

# ---------------------------------------------------------------- tasks
foreach ($name in $Expected.Keys) {
    Write-Host ''
    Write-Host "-- $name"
    $t = Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
    if (-not $t) { Write-Warn 'not registered (install-hq-services.ps1)'; continue }
    $i = Get-ScheduledTaskInfo -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
    Write-Host "   state       : $($t.State)$(if (-not $t.Settings.Enabled) { ' (DISABLED)' })"
    if ($i) {
        Write-Host "   last run    : $(Format-Time $i.LastRunTime)"
        Write-Host "   last result : $(Format-Result $name $i.LastTaskResult)"
        Write-Host "   next run    : $(Format-Time $i.NextRunTime)"
        if ($i.NumberOfMissedRuns) { Write-Host "   missed runs : $($i.NumberOfMissedRuns)" }
    }
    $a = @($t.Actions)[0]
    Write-Host "   action      : $($a.Execute) $($a.Arguments)"
    if (-not $t.Settings.Enabled) { Write-Warn 'task is disabled' }
    $wantCmd = Join-Path $HostDir $Expected[$name]
    $args0 = [string]$a.Arguments
    if ($args0.IndexOf($Vbs, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
        $args0.IndexOf($wantCmd, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
        Write-Warn "action does not point at this repo's run_hidden.vbs + $($Expected[$name])"
    }
    if ($i -and $name -ne 'HQ-dashboard') {
        $u = [uint32]([int64]$i.LastTaskResult -band 0xFFFFFFFF)
        $okCodes = @(0, 0x00041300, 0x00041301, 0x00041303)
        if ($name -eq 'HQ-daily-healthcheck') { $okCodes += 2 }
        if ($okCodes -notcontains $u) { Write-Warn 'last run did not succeed - read its log below' }
    }
}

# ---------------------------------------------------------------- run stamps
Write-Host ''
Write-Host "-- run stamps ($StateDir\runs)"
$runs = Join-Path $StateDir 'runs'
if (Test-Path -LiteralPath $runs) {
    $files = @(Get-ChildItem -LiteralPath $runs -Filter '*.json' -File | Sort-Object Name)
    if ($files.Count -eq 0) { Write-Host '   (none yet)' }
    foreach ($f in $files) {
        # Print the raw one-line JSON (exactly what the dashboard reads). Not via
        # ConvertFrom-Json: PowerShell 7 turns the ISO strings into localized dates.
        $raw = ([string](Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8)).Trim()
        try { $null = $raw | ConvertFrom-Json } catch { Write-Warn "$($f.Name): not valid JSON"; continue }
        $s = [regex]::Match($raw, '"last_start":\s*"([^"]+)"')
        $e = [regex]::Match($raw, '"last_end":\s*"([^"]+)"')
        $running = ''
        if ($s.Success -and (-not $e.Success -or [string]::CompareOrdinal($e.Groups[1].Value, $s.Groups[1].Value) -lt 0)) {
            $running = '   <- running (or ended without an end stamp)'
        }
        Write-Host "   $raw$running"
    }
} else {
    Write-Host '   (folder does not exist yet - nothing has run)'
}

# ---------------------------------------------------------------- logs
Write-Host ''
Write-Host "-- logs ($StateDir\logs; size and time only)"
$logs = Join-Path $StateDir 'logs'
if (Test-Path -LiteralPath $logs) {
    $lf = @(Get-ChildItem -LiteralPath $logs -File | Sort-Object Name)
    if ($lf.Count -eq 0) { Write-Host '   (none yet)' }
    foreach ($f in $lf) {
        Write-Host ("   {0,-30} {1,10:N0} bytes  {2}" -f $f.Name, $f.Length, $f.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))
    }
} else {
    Write-Host '   (folder does not exist yet)'
}

# ---------------------------------------------------------------- port 8123
Write-Host ''
Write-Host "-- port $Port"
$listen = @()
if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
    $listen = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}
if ($listen.Count -gt 0) {
    foreach ($l in $listen) {
        $pn = (Get-Process -Id $l.OwningProcess -ErrorAction SilentlyContinue).ProcessName
        Write-Host "   listening on $($l.LocalAddress):$Port  pid $($l.OwningProcess) ($pn)"
    }
    if (@($listen | Select-Object -ExpandProperty OwningProcess -Unique).Count -gt 1) {
        Write-Warn "more than one process listens on $Port (Windows lets a second python bind the same port) - stop the extra one"
    }
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/hq.html" -Method Head -UseBasicParsing -TimeoutSec 5
        Write-Host "   HTTP HEAD /hq.html -> $($r.StatusCode)"
    } catch {
        Write-Warn "port is open but HTTP HEAD /hq.html failed: $($_.Exception.Message)"
    }
} else {
    Write-Warn "nothing listens on $Port (dashboard down, or still doing its first scan)"
}

# ---------------------------------------------------------------- tailscale
Write-Host ''
Write-Host '-- tailscale serve status (read-only)'
$ts = Get-Command tailscale -ErrorAction SilentlyContinue
if ($ts) {
    & $ts.Source serve status 2>&1 | ForEach-Object { Write-Host "   $_" }
} else {
    Write-Host '   (tailscale CLI not on PATH)'
}

Write-Host ''
if ($script:Warnings -eq 0) {
    Write-Host 'RESULT: OK' -ForegroundColor Green
    exit 0
}
Write-Host "RESULT: $($script:Warnings) thing(s) to look at" -ForegroundColor Yellow
exit 1
