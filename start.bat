@echo off
chcp 65001 >nul
setlocal
set BS=\
set "HERE=%~dp0"
set "HOMEFILE=%LOCALAPPDATA%\anime-jp-sub\home.txt"

rem ===========================================================================
rem  One-click launcher for anime-jp-sub Web UI (Windows).
rem
rem  - First run: automatically creates .venv and installs Python dependencies
rem    (with automatic PyPI mirror fallback if needed).
rem  - Subsequent runs: starts the local Web UI immediately and opens browser.
rem  - Optional CLI passthrough: e.g. start.bat doctor / start.bat scan "D:\..."
rem
rem  ASCII-ONLY ON PURPOSE: cmd.exe mis-parses UTF-8 batch files after chcp.
rem ===========================================================================

echo ==========================================
echo   anime-jp-sub
echo ==========================================
echo.

rem ---- 1) Locate project root ----
set "PROJ=%HERE%"
if exist "%PROJ%\scripts\run_jp_sub.py" goto :found_proj

set "PROJ=%ANIME_JP_SUB_HOME%"
if defined PROJ if exist "%PROJ%\scripts\run_jp_sub.py" goto :found_proj

set "PROJ="
if exist "%HOMEFILE%" set /p PROJ=<"%HOMEFILE%"
if defined PROJ if exist "%PROJ%\scripts\run_jp_sub.py" goto :found_proj

echo [X] Cannot find the project folder (scripts\run_jp_sub.py).
echo.
echo     Put start.bat inside the anime-jp-sub folder and double-click it once.
echo     (After the first run, you can copy start.bat to your Desktop too.)
echo.
set "RC=1"
goto :fail_pause

:found_proj
if not "%PROJ:~2%"=="%BS%" if "%PROJ:~-1%"=="%BS%" set "PROJ=%PROJ:~0,-1%"
rem ---- 2) Pick or bootstrap Python environment ----
set "PYRUN="

rem 2a) Explicit ANIME_JP_SUB_PYTHON override (if it already has deps installed)
if defined ANIME_JP_SUB_PYTHON (
    call "%ANIME_JP_SUB_PYTHON%" -c "import faster_whisper, sudachipy, PIL" >nul 2>nul
    if not errorlevel 1 (
        set "PYRUN="%ANIME_JP_SUB_PYTHON%""
        goto :launch
    )
)

rem 2b) Existing project .venv
if exist "%PROJ%\.venv\Scripts\python.exe" (
    set "PYRUN="%PROJ%\.venv\Scripts\python.exe""
    goto :check_deps
)

rem 2c) First-time bootstrap: find system Python 3.10+ and create .venv
set "BASEPY="
if defined ANIME_JP_SUB_PYTHON call :try_python "%ANIME_JP_SUB_PYTHON%"
if defined BASEPY goto :create_venv
call :try_python py -3
if defined BASEPY goto :create_venv
call :try_python python
if defined BASEPY goto :create_venv

echo [X] Python 3.10+ not found (tried: py -3, python).
echo.
echo     Install Python 3.10 or 3.11 from:
echo         https://www.python.org/downloads/windows/
echo     Tick "Add Python to PATH" during installation, then double-click start.bat again.
echo.
echo     Already have Python installed elsewhere? Set ANIME_JP_SUB_PYTHON:
echo         setx ANIME_JP_SUB_PYTHON "C:\Python311\python.exe"
echo.
set "RC=1"
goto :fail_pause

:try_python
cmd /c %* -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set BASEPY=%*
exit /b 0

:create_venv
echo [1/2] First launch: creating virtual environment (.venv)...
call %BASEPY% -m venv "%PROJ%\.venv"
if not exist "%PROJ%\.venv\Scripts\python.exe" (
    echo [X] Failed to create .venv. Please check your Python installation.
    set "RC=1"
    goto :fail_pause
)
set "PYRUN="%PROJ%\.venv\Scripts\python.exe""

:check_deps
call %PYRUN% -c "import faster_whisper, sudachipy, PIL" >nul 2>nul
if not errorlevel 1 goto :launch

echo [2/2] Installing Python dependencies (first launch only, please wait)...
call %PYRUN% -m pip install -r "%PROJ%\requirements.txt"
if not errorlevel 1 goto :deps_ok

echo.
echo [!] Default PyPI failed, retrying via Tsinghua mirror...
call %PYRUN% -m pip install -r "%PROJ%\requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if not errorlevel 1 goto :deps_ok

echo.
echo [X] Dependency installation failed. Please check your network and try again.
set "RC=1"
goto :fail_pause

:deps_ok
echo.
echo Environment ready. Launching Web UI...
echo.

:launch
set "RC=0"
if "%~1"=="" goto :launch_web
if /i "%~1"=="--port" goto :launch_web_args
if /i "%~1"=="--no-open" goto :launch_web_args

call %PYRUN% "%PROJ%\scripts\run_jp_sub.py" %*
set "RC=%ERRORLEVEL%"
goto :finish

:launch_web
call %PYRUN% "%PROJ%\scripts\run_jp_sub.py" web
set "RC=%ERRORLEVEL%"
goto :finish

:launch_web_args
call %PYRUN% "%PROJ%\scripts\run_jp_sub.py" web %*
set "RC=%ERRORLEVEL%"
goto :finish

:finish
if not "%RC%"=="0" goto :fail_pause
exit /b 0

:fail_pause
echo.
echo Press any key to close.
pause >nul
exit /b %RC%
