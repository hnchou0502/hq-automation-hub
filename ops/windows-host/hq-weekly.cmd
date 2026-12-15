@echo off
REM ============================================================
REM  hq-weekly.cmd  --  Task Scheduler task "HQ-weekly-check"
REM  (HQ 24/7 host, Sundays 10:00). Registered by
REM  install-hq-services.ps1 as:
REM    wscript.exe "<this dir>\run_hidden.vbs" "<this dir>\hq-weekly.cmd"
REM  run_hidden.vbs = no console window, waits, passes the exit code.
REM
REM  Runs (from the hq repo root): python weekly\weekly.py
REM  weekly.py re-runs dashboard\scan.py, writes the week's report under
REM  books\ and then calls weekly\publish.py by itself, which pushes
REM  only that one report (hq red line #6, exception 5). publish.py is
REM  NOT run separately here: it needs the sha256 of the bytes that
REM  weekly.py just wrote, and only weekly.py knows it.
REM  Stop pushing on this host only: create weekly\NO-PUBLISH.
REM  Push heartbeat: %USERPROFILE%\.claude\.weekly-publish-last
REM  No "git pull" here on purpose: an unattended host must not take
REM  new code from hq main by itself (see weekly\README.md).
REM  Log : %USERPROFILE%\.hq\logs\HQ-weekly-check.log (stdout+stderr
REM        appended; rotated to .log.1 when > 2 MB)
REM  Runs: %USERPROFILE%\.hq\runs\HQ-weekly-check.json via
REM        ops\workers\stamp.py = {"id","last_start","last_end","rc"}
REM
REM  Overrides: HQ_PYTHON    (python exe; default: python on PATH)
REM             HQ_STATE_DIR (default %USERPROFILE%\.hq)
REM  Keep this file ASCII + CRLF: cmd.exe parses .cmd files in the
REM  OEM code page (cp950 here), so no Chinese text in this file.
REM  Overview: ops\README.md
REM ============================================================
setlocal EnableExtensions
set "ID=HQ-weekly-check"
set "PY=python"
if defined HQ_PYTHON set "PY=%HQ_PYTHON%"
set "STATE=%USERPROFILE%\.hq"
if defined HQ_STATE_DIR set "STATE=%HQ_STATE_DIR%"
set "LOG=%STATE%\logs\%ID%.log"
set "PYTHONIOENCODING=utf-8"
if not exist "%STATE%\logs" mkdir "%STATE%\logs"
pushd "%~dp0..\.."
if errorlevel 1 (
  >>"%LOG%" echo [%~nx0] cannot cd to the hq repo - exit 3
  exit /b 3
)

call :rotate
"%PY%" ops\workers\stamp.py %ID% start >>"%LOG%" 2>&1
"%PY%" weekly\weekly.py >>"%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
"%PY%" ops\workers\stamp.py %ID% end %RC% >>"%LOG%" 2>&1
popd
exit /b %RC%

:rotate
REM > 2 MB -> <id>.log.1 (one old generation kept)
if not exist "%LOG%" exit /b 0
for %%F in ("%LOG%") do if %%~zF GTR 2097152 move /y "%LOG%" "%LOG%.1" >nul 2>&1
exit /b 0
