@echo off
setlocal EnableExtensions

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "CORE_BIN=%APP_DIR%\librevm-core.exe"
set "SHARE_DIR=%APP_DIR%\share\librevm"
set "LOCALE_DIR=%APP_DIR%\share\locale"

if /I "%~1"=="--help" goto :usage
if /I "%~1"=="-h" goto :usage
if /I "%~1"=="--version" goto :version
if /I "%~1"=="-v" goto :version
if /I "%~1"=="--cli" goto :run_cli
if /I "%~1"=="--gui" (
    shift
    goto :run_gui
)
if "%~1"=="" goto :run_gui

echo Error: Unknown option: %~1 1>&2
goto :usage_error

:usage
echo Usage: librevm [OPTIONS] [COMMAND]
echo.
echo LibreVM - Virtual Machine Manager (Windows)
echo.
echo Options:
echo     --cli           Run CLI mode (pass arguments to librevm-core.exe)
echo     --gui           Run GUI mode (default if no arguments)
echo     --help          Show this help message
echo     --version       Show version information
echo.
echo Examples:
echo     librevm --cli --json host-info
echo     librevm --cli --json list
echo     librevm --gui
exit /b 0

:usage_error
call :usage
exit /b 1

:version
echo LibreVM 1.0.0
exit /b 0

:run_cli
shift
if not exist "%CORE_BIN%" (
    echo Error: librevm-core.exe not found at "%CORE_BIN%" 1>&2
    exit /b 1
)
"%CORE_BIN%" %*
exit /b %ERRORLEVEL%

:run_gui
set "PATH=%APP_DIR%;%PATH%"
set "PYTHONPATH=%SHARE_DIR%;%PYTHONPATH%"
set "LIBREVM_LOCALE_DIR=%LOCALE_DIR%"

where python >nul 2>&1
if errorlevel 1 (
    echo Error: Python 3 with GTK4/Libadwaita ^(PyGObject^) is required to launch the GUI on Windows. 1>&2
    echo You can still use CLI mode via: librevm --cli --json host-info 1>&2
    exit /b 1
)

python -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >nul 2>&1
if errorlevel 1 (
    echo Error: GTK4 and Libadwaita Python bindings ^(PyGObject^) were not found in Python. 1>&2
    echo Install GTK4/Libadwaita ^(e.g. via MSYS2^) or use CLI mode: librevm --cli --json host-info 1>&2
    exit /b 1
)

python "%SHARE_DIR%\librevm_gui.py" %*
exit /b %ERRORLEVEL%
