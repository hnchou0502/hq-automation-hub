<#
.SYNOPSIS
  Install (or remove) the three HQ Task Scheduler tasks on the 24/7 host,
  for the CURRENT user. No administrator rights needed.

.DESCRIPTION
  Tasks (root folder "\", run as the current user, "run only when the user
  is logged on" = Interactive, limited rights):

    HQ-dashboard          At logon of this user. Restart on failure every
                          1 minute, up to 999 times. No execution time limit.
                          MultipleInstances = IgnoreNew.
    HQ-daily-healthcheck  Daily 09:30. StartWhenAvailable (a missed run is
                          made up). Time limit 1 hour. IgnoreNew.
    HQ-weekly-check       Weekly, Sunday 10:00. StartWhenAvailable.
                          Time limit 1 hour. IgnoreNew.

  Action of every task:
    wscript.exe "<ops\windows-host\run_hidden.vbs>" "<ops\windows-host\hq-*.cmd>"
  (run_hidden.vbs = no console window flash; it waits and passes the exit
  code through, so "Last Run Result" is the python exit code.)

  Interactive logon is deliberate: the weekly push uses the git credential
  helper (gh, token in the Windows credential store), which is not
  reachable from a "run whether logged on or not" (S4U) task. This host
  signs in automatically after boot, so logon-bound tasks still run.

  Registering these tasks = putting automation into production (hq red
  line #3). Run without -DryRun only after the user agreed ("tong-yi gua
  pai-cheng"), and only after the old 24/7 host (Victus) has its tasks of
  the same names disabled: only one machine runs the automation at a time.
  Details: ops\README.md (this file is ASCII on purpose, see below).

  This file must stay pure ASCII: Windows PowerShell 5.1 reads a .ps1
  without BOM as ANSI and would garble any non-ASCII text.

.PARAMETER DryRun
  Build every task definition and print it; change nothing.
.PARAMETER Uninstall
  Stop and unregister the three tasks, and stop leftover dashboard
  processes started by hq-dashboard.cmd. Logs and run stamps in
  %USERPROFILE%\.hq are kept.
.PARAMETER Force
  Overwrite tasks that already exist (default: leave them untouched).
.PARAMETER StartDashboard
  After installing, start HQ-dashboard right away instead of waiting
  for the next logon.
.PARAMETER StopDashboard
  Only stop the running dashboard (task + its cmd.exe loop + serve.py);
  nothing is unregistered. It starts again at the next logon or with
  Start-ScheduledTask -TaskName HQ-dashboard (use this pair to reload
  serve.py/scan.py/templates after they changed). To keep it off:
  Disable-ScheduledTask -TaskName HQ-dashboard first.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File ops\windows-host\install-hq-services.ps1 -DryRun
.EXAMPLE
  pwsh -NoProfile -File ops\windows-host\install-hq-services.ps1 -Force -StartDashboard
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File ops\windows-host\install-hq-services.ps1 -StopDashboard
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File ops\windows-host\install-hq-services.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Uninstall,
    [switch]$Force,
    [switch]$StartDashboard,
    [switch]$StopDashboard
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- paths
$HostDir  = $PSScriptRoot
$HqRoot   = (Resolve-Path -LiteralPath (Join-Path $HostDir '..\..')).Path
$Vbs      = Join-Path $HostDir 'run_hidden.vbs'
$Wscript  = Join-Path $env:WINDIR 'System32\wscript.exe'
$UserId   = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$StateDir = Join-Path $env:USERPROFILE '.hq'
if ($env:HQ_STATE_DIR) { $StateDir = $env:HQ_STATE_DIR }

$Tasks = @(
    [pscustomobject]@{
        Name = 'HQ-dashboard'; Cmd = 'hq-dashboard.cmd'; Kind = 'logon'; At = $null
        Desc = 'HQ dashboard: python dashboard\serve.py --no-browser on port 8123 (supervised, restarts itself). Log: %USERPROFILE%\.hq\logs\HQ-dashboard.log. See hq\ops\README.md.'
    },
    [pscustomobject]@{
        Name = 'HQ-daily-healthcheck'; Cmd = 'hq-healthcheck.cmd'; Kind = 'daily'; At = '09:30'
        Desc = 'HQ daily health check: python dashboard\scan.py --healthcheck (exit 2 = anomalies, book written). Log: %USERPROFILE%\.hq\logs\HQ-daily-healthcheck.log. See hq\ops\README.md.'
    },
    [pscustomobject]@{
        Name = 'HQ-weekly-check'; Cmd = 'hq-weekly.cmd'; Kind = 'weekly'; At = '10:00'
        Desc = 'HQ weekly check: python weekly\weekly.py (writes the weekly report and pushes only that file via weekly\publish.py). Log: %USERPROFILE%\.hq\logs\HQ-weekly-check.log. See hq\ops\README.md.'
    }
)

function Write-Step([string]$Text) { Write-Host $Text }
function Write-Warn([string]$Text) { Write-Host ('WARN  ' + $Text) -ForegroundColor Yellow }

function Get-TimeToday([string]$HHmm) {
    $parts = $HHmm.Split(':')
    return [datetime]::Today.AddHours([int]$parts[0]).AddMinutes([int]$parts[1])
}

function Get-HqTask([string]$Name) {
    return Get-ScheduledTask -TaskPath '\' -TaskName $Name -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------- checks
function Test-Prerequisites {
    $problems = New-Object System.Collections.Generic.List[string]
    $must = @($Vbs, $Wscript,
              (Join-Path $HqRoot 'ops\workers\stamp.py'),
              (Join-Path $HqRoot 'dashboard\serve.py'),
              (Join-Path $HqRoot 'dashboard\scan.py'),
              (Join-Path $HqRoot 'weekly\weekly.py'),
              (Join-Path $HqRoot 'weekly\publish.py'))
    foreach ($t in $Tasks) { $must += (Join-Path $HostDir $t.Cmd) }
    foreach ($f in $must) {
        if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { $problems.Add("missing file: $f") }
    }
    foreach ($t in $Tasks) {
        $p = Join-Path $HostDir $t.Cmd
        if (Test-Path -LiteralPath $p -PathType Leaf) {
            $bytes = [IO.File]::ReadAllBytes($p)
            $bareLf = 0
            for ($i = 0; $i -lt $bytes.Length; $i++) {
                if ($bytes[$i] -eq 10 -and ($i -eq 0 -or $bytes[$i - 1] -ne 13)) { $bareLf++ }
                if ($bytes[$i] -gt 127) { $problems.Add("$($t.Cmd) is not pure ASCII"); break }
            }
            if ($bareLf -gt 0) { $problems.Add("$($t.Cmd) has $bareLf LF-only line ending(s); must be CRLF") }
        }
    }
    $py = $env:HQ_PYTHON
    if (-not $py) {
        $cmd = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd) { $problems.Add('python not found on PATH (set HQ_PYTHON or install Python)') }
        elseif ($cmd.Source -like '*\WindowsApps\*') {
            $problems.Add("python on PATH is the Microsoft Store stub ($($cmd.Source)); put the real Python first on PATH or set HQ_PYTHON")
        } else { $py = $cmd.Source }
    }
    $git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $git) { $problems.Add('git not found on PATH (weekly publish and repo checks need it)') }
    return [pscustomobject]@{ Problems = $problems; Python = $py; Git = $(if ($git) { $git.Source } else { $null }) }
}

# ---------------------------------------------------------------- definitions
function New-HqTaskDefinition($T) {
    $cmdPath = Join-Path $HostDir $T.Cmd
    $arg = '"{0}" "{1}"' -f $Vbs, $cmdPath
    $action = New-ScheduledTaskAction -Execute $Wscript -Argument $arg -WorkingDirectory $HqRoot
    $principal = New-ScheduledTaskPrincipal -UserId $UserId -LogonType Interactive -RunLevel Limited
    switch ($T.Kind) {
        'logon' {
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $UserId
            $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
                -ExecutionTimeLimit ([TimeSpan]::Zero) `
                -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        }
        'daily' {
            $trigger = New-ScheduledTaskTrigger -Daily -At (Get-TimeToday $T.At)
            # Local wall-clock time (no 'Z'): "09:30 on this machine", not UTC-synchronized.
            $trigger.StartBoundary = (Get-TimeToday $T.At).ToString('yyyy-MM-ddTHH:mm:ss')
            $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
                -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        }
        'weekly' {
            $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At (Get-TimeToday $T.At)
            $trigger.StartBoundary = (Get-TimeToday $T.At).ToString('yyyy-MM-ddTHH:mm:ss')
            $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
                -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        }
        default { throw "unknown kind $($T.Kind)" }
    }
    return New-ScheduledTask -Action $action -Principal $principal -Trigger $trigger `
        -Settings $settings -Description $T.Desc
}

function Format-HqTaskDefinition($T, $Def) {
    $a = $Def.Actions[0]
    $tr = $Def.Triggers[0]
    $s = $Def.Settings
    $p = $Def.Principal
    $kind = $tr.CimClass.CimClassName -replace '^MSFT_Task', '' -replace 'Trigger$', ''
    $when = switch ($T.Kind) {
        'logon'  { "at logon of $($tr.UserId)" }
        'daily'  { "daily at $($T.At) (StartBoundary $($tr.StartBoundary))" }
        'weekly' { "weekly on Sunday (DaysOfWeek=$($tr.DaysOfWeek)) at $($T.At) (StartBoundary $($tr.StartBoundary))" }
    }
    $restart = 'none'
    if ($s.RestartCount) { $restart = "every $($s.RestartInterval), max $($s.RestartCount)" }
    $limit = $s.ExecutionTimeLimit
    if ($limit -eq 'PT0S') { $limit = 'PT0S (no limit)' }
    $lines = @(
        "  Task        : \$($T.Name)",
        "  Execute     : $($a.Execute)",
        "  Arguments   : $($a.Arguments)",
        "  WorkingDir  : $($a.WorkingDirectory)",
        "  Trigger     : $kind - $when",
        "  Principal   : $($p.UserId) / LogonType=$($p.LogonType) / RunLevel=$($p.RunLevel)",
        "  Settings    : MultipleInstances=$($s.MultipleInstances); ExecutionTimeLimit=$limit; StartWhenAvailable=$($s.StartWhenAvailable); RestartOnFailure=$restart",
        "  Description : $($Def.Description)"
    )
    return ($lines -join [Environment]::NewLine)
}

# ---------------------------------------------------------------- uninstall
function Stop-HqDashboardProcesses {
    # hq-dashboard.cmd loops; stopping the task kills wscript.exe only, so
    # the cmd.exe loop and its python child can survive. Find them by the
    # command line that points at THIS repo's hq-dashboard.cmd.
    $needle = (Join-Path $HostDir 'hq-dashboard.cmd')
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $loops = @($all | Where-Object {
        ($_.Name -eq 'cmd.exe' -or $_.Name -eq 'wscript.exe') -and $_.CommandLine -and
        $_.CommandLine.IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0 })
    $loopIds = @($loops | ForEach-Object { $_.ProcessId })
    $children = @($all | Where-Object { $loopIds -contains $_.ParentProcessId -and $_.Name -like 'python*' })
    $victims = @($loops) + @($children)
    if ($victims.Count -eq 0) { Write-Step '  no leftover hq-dashboard.cmd / serve.py processes'; return }
    foreach ($v in $victims) {
        if ($DryRun) { Write-Step "  [dry-run] would stop $($v.Name) pid $($v.ProcessId)" }
        else {
            Stop-Process -Id $v.ProcessId -Force -ErrorAction SilentlyContinue
            Write-Step "  stopped $($v.Name) pid $($v.ProcessId)"
        }
    }
}

function Invoke-Uninstall {
    Write-Step "== Uninstall HQ tasks for $UserId$(if ($DryRun) { ' (dry run: nothing is changed)' })"
    foreach ($t in $Tasks) {
        $existing = Get-HqTask $t.Name
        if (-not $existing) { Write-Step "  $($t.Name): not registered"; continue }
        if ($DryRun) { Write-Step "  [dry-run] would stop and unregister \$($t.Name) (state $($existing.State))"; continue }
        Stop-ScheduledTask -TaskPath '\' -TaskName $t.Name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskPath '\' -TaskName $t.Name -Confirm:$false
        Write-Step "  $($t.Name): stopped and unregistered"
    }
    Stop-HqDashboardProcesses
    Write-Step "  kept: $StateDir (logs and run stamps)"
}

# ---------------------------------------------------------------- install
function Invoke-Install {
    Write-Step "== Install HQ tasks for $UserId$(if ($DryRun) { ' (dry run: nothing is changed)' })"
    Write-Step "  hq repo : $HqRoot"
    Write-Step "  wrapper : $Vbs"
    Write-Step "  state   : $StateDir (logs\, runs\)"
    Write-Step "  shell   : PowerShell $($PSVersionTable.PSVersion) ($($PSVersionTable.PSEdition))"
    $pre = Test-Prerequisites
    Write-Step "  python  : $(if ($pre.Python) { $pre.Python } else { '(not found)' })"
    Write-Step "  git     : $(if ($pre.Git) { $pre.Git } else { '(not found)' })"
    if ($pre.Problems.Count -gt 0) {
        foreach ($p in $pre.Problems) { Write-Warn $p }
        if (-not $DryRun) { Write-Host 'ABORT: fix the problems above first.' -ForegroundColor Red; return 1 }
    } else {
        Write-Step '  prerequisites: OK'
    }

    $rc = 0
    foreach ($t in $Tasks) {
        $def = New-HqTaskDefinition $t
        $existing = Get-HqTask $t.Name
        $state = 'new'
        if ($existing) { $state = "exists (state $($existing.State))" }
        Write-Step ''
        Write-Step "-- $($t.Name): $state"
        Write-Step (Format-HqTaskDefinition $t $def)
        if ($existing -and -not $Force) {
            Write-Step '  -> left untouched (already registered; use -Force to overwrite)'
            continue
        }
        if ($DryRun) {
            Write-Step "  -> [dry-run] would register$(if ($existing) { ' (overwrite)' })"
            continue
        }
        try {
            Register-ScheduledTask -TaskPath '\' -TaskName $t.Name -InputObject $def -Force | Out-Null
            Write-Step '  -> registered'
        } catch {
            Write-Host "  -> FAILED: $($_.Exception.Message)" -ForegroundColor Red
            $rc = 1
        }
    }

    if (-not $DryRun) {
        foreach ($d in @((Join-Path $StateDir 'logs'), (Join-Path $StateDir 'runs'))) {
            if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
        }
        # Mark this machine as THE 24/7 host: weekly\weekly.py pushes the weekly report only when
        # %USERPROFILE%\.hq\primary-host exists, so an old host that later pulls hq cannot push too.
        $marker = Join-Path $StateDir 'primary-host'
        if (-not (Test-Path -LiteralPath $marker)) {
            $txt = "$env:COMPUTERNAME is the HQ 24/7 host (set by install-hq-services.ps1). Weekly reports are pushed only from a machine that has this file.`n"
            [IO.File]::WriteAllText($marker, $txt)
            Write-Step "  marked this machine as the 24/7 host: $marker"
        }
        if ($StartDashboard -and $rc -eq 0) {
            Start-ScheduledTask -TaskPath '\' -TaskName 'HQ-dashboard'
            Write-Step ''
            Write-Step 'HQ-dashboard started (give the first scan ~10-60 s before opening http://127.0.0.1:8123/hq.html).'
        }
    } elseif ($StartDashboard) {
        Write-Step ''
        Write-Step '[dry-run] would start HQ-dashboard now (-StartDashboard)'
    }

    Write-Step ''
    Write-Step 'Next: ops\windows-host\verify-hq-services.ps1 (read-only status).'
    Write-Step 'Phone/Mac access over the tailnet: ops\windows-host\tailscale-serve.md.'
    Write-Step 'Reminder: only one machine runs the automation - disable these task names on Victus.'
    return $rc
}

function Invoke-StopDashboard {
    Write-Step "== Stop HQ-dashboard (nothing is unregistered)$(if ($DryRun) { ' (dry run: nothing is changed)' })"
    $t = Get-HqTask 'HQ-dashboard'
    if (-not $t) { Write-Step '  HQ-dashboard: not registered' }
    elseif ($DryRun) { Write-Step "  [dry-run] would Stop-ScheduledTask \HQ-dashboard (state $($t.State))" }
    else {
        Stop-ScheduledTask -TaskPath '\' -TaskName 'HQ-dashboard' -ErrorAction SilentlyContinue
        Write-Step '  HQ-dashboard task stopped'
    }
    Stop-HqDashboardProcesses
    Write-Step '  It starts again at the next logon, or now with: Start-ScheduledTask -TaskName HQ-dashboard'
    Write-Step '  To keep it off: Disable-ScheduledTask -TaskName HQ-dashboard'
}

# ---------------------------------------------------------------- main
if ($StopDashboard) {
    Invoke-StopDashboard
    exit 0
}
if ($Uninstall) {
    Invoke-Uninstall
    exit 0
}
$code = Invoke-Install
exit $code
