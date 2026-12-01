@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONPATH=%~dp0;%PYTHONPATH%"

echo ===================================================
echo   Automated Job Discovery ^& Queue Prep (Windows 10/11)
echo ===================================================

set "EXIT_CODE=0"
where python >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] python not found in PATH. Ensure Python 3.10+ is installed.
    set "EXIT_CODE=1"
    goto :finish
)

python -u -m resume_agent.discovery.discover %*
set "DISC_EXIT=%ERRORLEVEL%"
if %DISC_EXIT% NEQ 0 (
    echo [ERROR] discover failed with exit code %DISC_EXIT%.
    set "EXIT_CODE=%DISC_EXIT%"
    goto :finish
)

if not exist "%~dp0data\jobs.db" goto :after_db_status
echo.
python -u -m resume_agent.core.db status
set "DB_EXIT=%ERRORLEVEL%"
if %DB_EXIT% NEQ 0 (
    echo [ERROR] db status failed with exit code %DB_EXIT%.
    set "EXIT_CODE=%DB_EXIT%"
    goto :finish
)
:after_db_status

echo.
echo Discovery and queue prep complete! Run run_agent.bat to process staged jobs.

:finish
set "SHOULD_PAUSE=0"
if defined CMDCMDLINE (
    set "CMD_LINE=%CMDCMDLINE:"=%"
) else (
    set "CMD_LINE="
)
echo "%CMD_LINE%" | find /i "/c" >nul 2>nul && set "SHOULD_PAUSE=1"
if defined RESUME_AGENT_NO_PAUSE set "SHOULD_PAUSE=0"
if defined PYTEST_CURRENT_TEST set "SHOULD_PAUSE=0"
for %%A in (%*) do (
    if /i "%%~A"=="--trigger" set "SHOULD_PAUSE=0"
    if /i "%%~A"=="--check" set "SHOULD_PAUSE=0"
    if /i "%%~A"=="--dry-run" set "SHOULD_PAUSE=0"
    if /i "%%~A"=="--help" set "SHOULD_PAUSE=0"
    if /i "%%~A"=="-h" set "SHOULD_PAUSE=0"
)
if "%SHOULD_PAUSE%"=="1" pause
popd
endlocal & exit /b %EXIT_CODE%
