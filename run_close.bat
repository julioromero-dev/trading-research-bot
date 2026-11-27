@echo off
REM 16:05 New York run (task TradingResearchBot-Close, setup_close_task.ps1):
REM records fills and closes bot trades at the end of their 5-trading-day window
REM (21:00 UTC on day 5). Output is appended to today's daily run log.
setlocal
cd /d "%~dp0"
set PY=python
set PYTHONIOENCODING=utf-8
if not exist reports\logs mkdir reports\logs
for /f %%i in ('call %PY% -c "import datetime; print(datetime.date.today())"') do set TODAY=%%i
set LOG=reports\logs\run_%TODAY%.txt
echo.>> %LOG%
echo ==== oanda_reconcile.py - 16:05 window-end close started %time% ====>> %LOG%
%PY% oanda_reconcile.py >> %LOG% 2>&1
set RC=%errorlevel%
if %RC%==0 (
    echo ==== window-end close finished OK ====>> %LOG%
) else (
    echo ==== FAILED: window-end close - exit code %RC% ====>> %LOG%
)
exit /b %RC%
