@echo off
REM Daily run: research -> check OANDA fills -> OANDA orders -> grade old setups -> weights copy.
REM Every step's output goes to reports\logs\run_YYYY-MM-DD.txt, with its
REM exit code and a "FAILED:" line if it didn't finish cleanly.
REM
REM Task Scheduler starts this many times a day (9:30, hourly to 4pm, log on,
REM unlock) so missed or failed runs get retried. run_guard.py makes the extra
REM starts exit straight away once today's run has finished "all steps OK",
REM skips the run when there's no internet, and uses a lock file so two runs
REM never overlap (a lock left by a crash is cleared automatically).
setlocal
REM Run from the folder this .bat file is in, wherever the project lives (%~dp0 = that folder)
cd /d "%~dp0"
set PY=python
REM Python writes UTF-8 to the log file instead of crashing on symbols like the star/warning signs
set PYTHONIOENCODING=utf-8
set FAILCOUNT=0

if not exist reports\logs mkdir reports\logs
for /f %%i in ('call %PY% -c "import datetime; print(datetime.date.today())"') do set TODAY=%%i
set LOG=reports\logs\run_%TODAY%.txt

REM No ">> %LOG%" here: run_guard.py writes to the log itself (see note() in run_guard.py)
%PY% run_guard.py start
set GUARD=%errorlevel%
REM 10 = already finished OK today, 11 = another run in progress: nothing to do, not an error
if %GUARD%==10 exit /b 0
if %GUARD%==11 exit /b 0
REM 13 = Saturday or Sunday: markets closed, no run (already logged), not an error
if %GUARD%==13 exit /b 0
REM 12 = no internet (already logged): exit with an error so Task Scheduler shows it; next trigger retries
if %GUARD%==12 exit /b 1
if not %GUARD%==0 (
    echo ==== FAILED: run_guard.py - exit code %GUARD% ====>> %LOG%
    exit /b 1
)

echo.>> %LOG%
echo ######## Daily run started %date% %time% ########>> %LOG%

call :step "main.py - research reports" main.py ALL
call :step "oanda_reconcile.py - check fills and closes" oanda_reconcile.py
call :step "oanda_bridge.py - OANDA orders" oanda_bridge.py
call :step "check_results.py - grade setups" check_results.py
call :step "build_clean_views.py - clean trade log for stats" build_clean_views.py
call :step "train.py - training (frozen) + dated weights copy" train.py

if %FAILCOUNT%==0 (
    echo ######## Daily run finished %date% %time% - all steps OK ########>> %LOG%
) else (
    echo ######## Daily run finished %date% %time% - FAILED: %FAILCOUNT% step^(s^) failed, search this file for FAILED ########>> %LOG%
)
%PY% run_guard.py finish
exit /b %FAILCOUNT%


:step
REM %1 = label (no parentheses - they break the if-blocks below), %2 = script, %3 = optional argument
echo.>> %LOG%
echo ==== %~1 started %time% ====>> %LOG%
%PY% %2 %3 >> %LOG% 2>&1
set RC=%errorlevel%
if %RC%==0 (
    echo ==== %~1 finished OK, exit code 0 ====>> %LOG%
) else (
    echo ==== FAILED: %~1 - exit code %RC% ====>> %LOG%
    set /a FAILCOUNT+=1
)
exit /b 0
