@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONPATH=%~dp0;%PYTHONPATH%"

where python >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] python not found in PATH. Ensure Python 3.10+ is installed.
    set "APPLY_EXIT=1"
    goto :finish
)

where pdflatex >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    if exist "%LOCALAPPDATA%\Programs\MiKTeX\miktex\bin\x64\pdflatex.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\MiKTeX\miktex\bin\x64;%PATH%"
    ) else if exist "%ProgramFiles%\MiKTeX\miktex\bin\x64\pdflatex.exe" (
        set "PATH=%ProgramFiles%\MiKTeX\miktex\bin\x64;%PATH%"
    ) else if exist "%ProgramFiles(x86)%\MiKTeX\miktex\bin\x64\pdflatex.exe" (
        set "PATH=%ProgramFiles(x86)%\MiKTeX\miktex\bin\x64;%PATH%"
    )
)

python -m resume_agent.apply.apply_jobs %*
set "APPLY_EXIT=%ERRORLEVEL%"

set "SKIP_STATUS=0"
if %APPLY_EXIT% NEQ 0 set "SKIP_STATUS=1"
if not exist "%~dp0data\jobs.db" set "SKIP_STATUS=1"
for %%A in (%*) do (
    if /i "%%~A"=="--dry-run" set "SKIP_STATUS=1"
    if /i "%%~A"=="--help" set "SKIP_STATUS=1"
    if /i "%%~A"=="-h" set "SKIP_STATUS=1"
    if /i "%%~A"=="--db-path" set "SKIP_STATUS=1"
    echo "%%~A" | findstr /i /c:"--db-path=" >nul && set "SKIP_STATUS=1"
)
if "%SKIP_STATUS%"=="0" (
    echo.
    python -m resume_agent.core.db status
)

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
endlocal & exit /b %APPLY_EXIT%
