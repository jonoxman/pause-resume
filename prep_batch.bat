@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONPATH=%~dp0;%PYTHONPATH%"

echo ===================================================
echo   Resume Tailoring Queue Preprocessor (Windows 10/11)
echo ===================================================

set "EXIT_CODE=0"
where python >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] python not found in PATH. Ensure Python 3.10+ is installed.
    set "EXIT_CODE=1"
    goto :finish
)

python -m resume_agent.discovery.prep_queue %*
set "PREP_EXIT=%ERRORLEVEL%"
if %PREP_EXIT% NEQ 0 (
    echo [ERROR] prep_queue failed with exit code %PREP_EXIT%.
    set "EXIT_CODE=%PREP_EXIT%"
    goto :finish
)

echo.
echo Queue ready! Run run_agent.bat to process staged jobs.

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
