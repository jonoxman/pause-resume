@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONPATH=%~dp0;%PYTHONPATH%"

echo ===================================================
echo   Isolated Antigravity Resume Tailoring Runner
echo ===================================================

set "EXIT_CODE=0"
where python >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] python not found in PATH. Ensure Python 3.10+ is installed.
    set "EXIT_CODE=1"
    goto :finish
)

where agy >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    if exist "%LOCALAPPDATA%\agy\bin\agy.exe" (
        set "PATH=%LOCALAPPDATA%\agy\bin;%PATH%"
    )
)
where agy >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Antigravity CLI ^(agy^) not found in PATH.
    set "EXIT_CODE=1"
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
where pdflatex >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] pdflatex not found in PATH or standard MiKTeX folders. Ensure MiKTeX is installed.
    set "EXIT_CODE=1"
    goto :finish
)

python -u -m resume_agent.tailoring.run_agent %*
set "EXIT_CODE=%ERRORLEVEL%"

if %EXIT_CODE% NEQ 0 (
    echo.
    echo [ERROR] Agent batch exited with code %EXIT_CODE%.
    goto :finish
)

echo.
echo Batch complete. Check tailored_resumes\batch_summary.csv or run `python -m resume_agent.core.db status`.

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
