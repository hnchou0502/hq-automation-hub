@echo off
REM ============================================================
REM  hq-dashboard.cmd  --  Task Scheduler task "HQ-dashboard"
REM  (HQ 24/7 host). Registered by install-hq-services.ps1 as:
REM    wscript.exe "<this dir>\run_hidden.vbs" "<this dir>\hq-dashboard.cmd"
REM  run_hidden.vbs = no console window, waits, passes the exit code.
REM
REM  Runs (from the hq repo root): python dashboard\serve.py --no-browser
REM  Log : %USERPROFILE%\.hq\logs\HQ-dashboard.log (stdout+stderr
REM        appended; rotated to .log.1 when > 2 MB, checked before
REM        every start of serve.py)
REM  Runs: %USERPROFILE%\.hq\runs\HQ-dashboard.json via
REM        ops\workers\stamp.py = {"id","last_start","last_end","rc"}
REM
REM  Supervisor loop: serve.py exits 0 when port 8123 is already
REM  served (another instance) -> stop. Any other exit code -> wait
REM  60 s and start it again. Task Scheduler's "restart on failure"
REM  is set too, but it only fires when the task fails to launch,
REM  not when the program returns a non-zero exit code.
REM  Stop file: %USERPROFILE%\.hq\HQ-dashboard.stop -> no (re)start.
REM
REM  Overrides: HQ_PYTHON    (python exe; default: python on PATH)
REM             HQ_STATE_DIR (default %USERPROFILE%\.hq)
REM  Keep this file ASCII + CRLF: cmd.exe parses .cmd files in the
REM  OEM code page (cp950 here), so no Chinese text in this file.
REM  Overview: ops\README.md
REM ============================================================
setlocal EnableExtensions
set "ID=HQ-dashboard"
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

:loop
if exist "%STATE%\%ID%.stop" (
  >>"%LOG%" echo [%~nx0] stop file present - not starting serve.py
  set "RC=0"
  goto done
)
call :rotate
"%PY%" ops\workers\stamp.py %ID% start >>"%LOG%" 2>&1
"%PY%" dashboard\serve.py --no-browser >>"%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
"%PY%" ops\workers\stamp.py %ID% end %RC% >>"%LOG%" 2>&1
if "%RC%"=="0" goto done
>>"%LOG%" echo [%~nx0] serve.py exited rc=%RC% - restarting in 60 s
REM ping is the delay: `timeout` aborts when there is no console.
ping -n 61 127.0.0.1 >nul
goto loop

:done
popd
exit /b %RC%

:rotate
REM > 2 MB -> <id>.log.1 (one old generation kept)
if not exist "%LOG%" exit /b 0
for %%F in ("%LOG%") do if %%~zF GTR 2097152 move /y "%LOG%" "%LOG%.1" >nul 2>&1
exit /b 0
