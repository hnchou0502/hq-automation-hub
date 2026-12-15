@echo off
REM ============================================================
REM  hq-healthcheck.cmd  --  Task Scheduler task
REM  "HQ-daily-healthcheck" (HQ 24/7 host, daily 09:30).
REM  Registered by install-hq-services.ps1 as:
REM    wscript.exe "<this dir>\run_hidden.vbs" "<this dir>\hq-healthcheck.cmd"
REM  run_hidden.vbs = no console window, waits, passes the exit code.
REM
REM  Runs (from the hq repo root): python dashboard\scan.py --healthcheck
REM  Exit code: 0 = normal (zero output); 2 = anomalies found and the
REM  day's health book was written under books\ - not a failure.
REM  Log : %USERPROFILE%\.hq\logs\HQ-daily-healthcheck.log (stdout+
REM        stderr appended; rotated to .log.1 when > 2 MB)
REM  Runs: %USERPROFILE%\.hq\runs\HQ-daily-healthcheck.json via
REM        ops\workers\stamp.py = {"id","last_start","last_end","rc"}
REM
REM  Overrides: HQ_PYTHON    (python exe; default: python on PATH)
REM             HQ_STATE_DIR (default %USERPROFILE%\.hq)
REM  Keep this file ASCII + CRLF: cmd.exe parses .cmd files in the
REM  OEM code page (cp950 here), so no Chinese text in this file.
REM  Overview: ops\README.md
REM ============================================================
setlocal EnableExtensions
set "ID=HQ-daily-healthcheck"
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
"%PY%" dashboard\scan.py --healthcheck >>"%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
"%PY%" ops\workers\stamp.py %ID% end %RC% >>"%LOG%" 2>&1
popd
exit /b %RC%

:rotate
REM > 2 MB -> <id>.log.1 (one old generation kept)
if not exist "%LOG%" exit /b 0
for %%F in ("%LOG%") do if %%~zF GTR 2097152 move /y "%LOG%" "%LOG%.1" >nul 2>&1
exit /b 0
