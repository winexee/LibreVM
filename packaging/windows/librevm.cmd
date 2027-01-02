@echo off
setlocal EnableExtensions DisableDelayedExpansion

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

set "CORE_BIN=%APP_DIR%\librevm-core.exe"
if not exist "%CORE_BIN%" (
    if exist "%APP_DIR%\..\..\target\release\librevm-core.exe" (
        for %%I in ("%APP_DIR%\..\..\target\release\librevm-core.exe") do set "CORE_BIN=%%~fI"
    ) else if exist "%APP_DIR%\..\..\target\debug\librevm-core.exe" (
        for %%I in ("%APP_DIR%\..\..\target\debug\librevm-core.exe") do set "CORE_BIN=%%~fI"
    )
)

set "SHARE_DIR=%APP_DIR%\share\librevm"
if not exist "%SHARE_DIR%\librevm_gui.py" (
    if exist "%APP_DIR%\..\..\usr\share\librevm\librevm_gui.py" (
        for %%I in ("%APP_DIR%\..\..\usr\share\librevm") do set "SHARE_DIR=%%~fI"
    )
)

set "LOCALE_DIR=%APP_DIR%\share\locale"
if not exist "%LOCALE_DIR%" (
    if exist "%APP_DIR%\..\..\build\windows\locale" (
        for %%I in ("%APP_DIR%\..\..\build\windows\locale") do set "LOCALE_DIR=%%~fI"
    )
)

set "RUNTIME_DIR=%APP_DIR%\runtime"
if not exist "%RUNTIME_DIR%\bin\python.exe" (
    if exist "%APP_DIR%\..\..\build\windows\runtime\bin\python.exe" (
        for %%I in ("%APP_DIR%\..\..\build\windows\runtime") do set "RUNTIME_DIR=%%~fI"
    )
)

set "GUI_SCRIPT=%SHARE_DIR%\librevm_gui.py"
set "LOG_BASE=%LOCALAPPDATA%"
if "%LOG_BASE%"=="" set "LOG_BASE=%TEMP%"
set "LOG_DIR=%LOG_BASE%\LibreVM\logs"
set "LOG_FILE=%LOG_DIR%\startup.log"

set "FIRST_ARG=%~1"
if /I "%FIRST_ARG%"=="--help" goto :usage
if /I "%FIRST_ARG%"=="-h" goto :usage
if /I "%FIRST_ARG%"=="--version" goto :version
if /I "%FIRST_ARG%"=="-v" goto :version
if /I "%FIRST_ARG%"=="--cli" goto :run_cli
if /I "%FIRST_ARG%"=="--gui" goto :run_gui_shifted
if "%FIRST_ARG%"=="" goto :run_gui

echo Error: Unknown option: %FIRST_ARG% 1>&2
call :usage
exit /b 1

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

:version
echo LibreVM 1.4.1
exit /b 0

:run_cli
if not exist "%CORE_BIN%" (
    echo Error: librevm-core.exe not found at "%CORE_BIN%" 1>&2
    exit /b 1
)
shift
set "CLI_ARGS="
:collect_cli_args
if "%~1"=="" goto :exec_cli
set "CLI_ARGS=%CLI_ARGS% %1"
shift
goto :collect_cli_args

:exec_cli
if exist "%RUNTIME_DIR%\bin" set "PATH=%RUNTIME_DIR%\bin;%PATH%"
if "%LIBREVM_QEMU_BIN%"=="" (
    if exist "%APP_DIR%\qemu\qemu-system-x86_64.exe" (
        set "LIBREVM_QEMU_BIN=%APP_DIR%\qemu\qemu-system-x86_64.exe"
    ) else if exist "%RUNTIME_DIR%\bin\qemu-system-x86_64.exe" (
        set "LIBREVM_QEMU_BIN=%RUNTIME_DIR%\bin\qemu-system-x86_64.exe"
    )
)
if "%LIBREVM_QEMU_IMG_BIN%"=="" (
    if exist "%APP_DIR%\qemu\qemu-img.exe" (
        set "LIBREVM_QEMU_IMG_BIN=%APP_DIR%\qemu\qemu-img.exe"
    ) else if exist "%RUNTIME_DIR%\bin\qemu-img.exe" (
        set "LIBREVM_QEMU_IMG_BIN=%RUNTIME_DIR%\bin\qemu-img.exe"
    )
)
if "%LIBREVM_OVMF_DIR%"=="" (
    if exist "%APP_DIR%\share\OVMF" (
        set "LIBREVM_OVMF_DIR=%APP_DIR%\share\OVMF"
    ) else if exist "%RUNTIME_DIR%\share\qemu" (
        set "LIBREVM_OVMF_DIR=%RUNTIME_DIR%\share\qemu"
    )
)
"%CORE_BIN%"%CLI_ARGS%
exit /b %ERRORLEVEL%

:run_gui_shifted
shift
set "GUI_ARGS="
:collect_gui_args
if "%~1"=="" goto :run_gui_launch
set "GUI_ARGS=%GUI_ARGS% %1"
shift
goto :collect_gui_args

:run_gui
set "GUI_ARGS="

:run_gui_launch
if not exist "%GUI_SCRIPT%" (
    call :log_line "ERROR: GUI script not found at %GUI_SCRIPT%"
    echo.
    echo [LibreVM] Startup failed: GUI module was not found.
    echo Expected path: "%GUI_SCRIPT%"
    echo Log file: "%LOG_FILE%"
    echo.
    call :maybe_pause
    exit /b 1
)

for %%I in ("%CORE_BIN%") do set "CORE_DIR=%%~dpI"
if "%CORE_DIR:~-1%"=="\" set "CORE_DIR=%CORE_DIR:~0,-1%"

set "BASE_PATH=%PATH%"
if exist "%CORE_DIR%" set "BASE_PATH=%CORE_DIR%;%BASE_PATH%"
set "PATH=%APP_DIR%;%BASE_PATH%"

if "%PYTHONPATH%"=="" (
    set "PYTHONPATH=%SHARE_DIR%"
) else (
    set "PYTHONPATH=%SHARE_DIR%;%PYTHONPATH%"
)
if exist "%LOCALE_DIR%" set "LIBREVM_LOCALE_DIR=%LOCALE_DIR%"

set "FOUND_PY_DESC="
set "FOUND_PY_MODE="
set "FOUND_PY_BIN="
set "SELECTED_PY_MODE="
set "SELECTED_PY_BIN="
set "SELECTED_MSYS_PREFIX="
set "PROBE_ERR=%TEMP%\librevm-probe-%RANDOM%%RANDOM%.tmp"
set "LAST_PROBE_ERR="

rem 0. Bundled self-contained runtime next to librevm.cmd (%~dp0runtime\bin\python.exe)
call :probe_bundled_runtime "%RUNTIME_DIR%"
if not "%SELECTED_PY_MODE%"=="" goto :launch_gui

rem 1. MSYS2 UCRT64 Python
call :probe_msys "C:\msys64\ucrt64"
if not "%SELECTED_PY_MODE%"=="" goto :launch_gui

rem 2. MSYS2 MINGW64 Python
call :probe_msys "C:\msys64\mingw64"
if not "%SELECTED_PY_MODE%"=="" goto :launch_gui

rem 3. Python Launcher (py -3)
call :probe_py_launcher
if not "%SELECTED_PY_MODE%"=="" goto :launch_gui

rem 4. python on PATH (must be a real interpreter, not Microsoft Store stub)
call :probe_path_python
if not "%SELECTED_PY_MODE%"=="" goto :launch_gui

rem No interpreter with PyGObject + GTK4 + Libadwaita found
if "%FOUND_PY_DESC%"=="" goto :missing_python
goto :missing_gtk

:probe_bundled_runtime
set "CAND_PREFIX=%~1"
set "CAND_BIN=%CAND_PREFIX%\bin\python.exe"
if not exist "%CAND_BIN%" exit /b 0
set "OLD_PATH=%PATH%"
set "OLD_PYHOME=%PYTHONHOME%"
set "OLD_NOUSERSITE=%PYTHONNOUSERSITE%"
set "OLD_GI=%GI_TYPELIB_PATH%"
set "OLD_GSET=%GSETTINGS_SCHEMA_DIR%"
set "OLD_PIXBUF=%GDK_PIXBUF_MODULE_FILE%"
set "OLD_XDG=%XDG_DATA_DIRS%"
set "OLD_FONTS=%FONTCONFIG_PATH%"
set "PATH=%CAND_PREFIX%\bin;%APP_DIR%;%BASE_PATH%"
set "PYTHONHOME=%CAND_PREFIX%"
set "PYTHONNOUSERSITE=1"
set "GI_TYPELIB_PATH=%CAND_PREFIX%\lib\girepository-1.0"
set "GSETTINGS_SCHEMA_DIR=%CAND_PREFIX%\share\glib-2.0\schemas"
set "XDG_DATA_DIRS=%CAND_PREFIX%\share"
if exist "%CAND_PREFIX%\etc\fonts" set "FONTCONFIG_PATH=%CAND_PREFIX%\etc\fonts"
for /d %%D in ("%CAND_PREFIX%\lib\gdk-pixbuf-2.0\*") do if exist "%%~D\loaders.cache" set "GDK_PIXBUF_MODULE_FILE=%%~D\loaders.cache"
if "%FOUND_PY_DESC%"=="" set "FOUND_PY_DESC=%CAND_BIN%"
"%CAND_BIN%" -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >nul 2>"%PROBE_ERR%"
if errorlevel 1 (
    call :capture_probe_err "%CAND_BIN%"
    set "PATH=%OLD_PATH%"
    set "PYTHONHOME=%OLD_PYHOME%"
    set "PYTHONNOUSERSITE=%OLD_NOUSERSITE%"
    set "GI_TYPELIB_PATH=%OLD_GI%"
    set "GSETTINGS_SCHEMA_DIR=%OLD_GSET%"
    set "GDK_PIXBUF_MODULE_FILE=%OLD_PIXBUF%"
    set "XDG_DATA_DIRS=%OLD_XDG%"
    set "FONTCONFIG_PATH=%OLD_FONTS%"
    exit /b 0
)
set "SELECTED_PY_MODE=bin"
set "SELECTED_PY_BIN=%CAND_BIN%"
set "SELECTED_MSYS_PREFIX=%CAND_PREFIX%"
if exist "%PROBE_ERR%" del /f /q "%PROBE_ERR%" >nul 2>&1
exit /b 0

:probe_msys
set "CAND_PREFIX=%~1"
set "CAND_BIN=%CAND_PREFIX%\bin\python.exe"
if not exist "%CAND_BIN%" exit /b 0
set "OLD_PATH=%PATH%"
set "OLD_GI=%GI_TYPELIB_PATH%"
set "OLD_GSET=%GSETTINGS_SCHEMA_DIR%"
set "OLD_PIXBUF=%GDK_PIXBUF_MODULE_FILE%"
set "OLD_XDG=%XDG_DATA_DIRS%"
set "PATH=%CAND_PREFIX%\bin;%APP_DIR%;%BASE_PATH%"
set "GI_TYPELIB_PATH=%CAND_PREFIX%\lib\girepository-1.0"
set "GSETTINGS_SCHEMA_DIR=%CAND_PREFIX%\share\glib-2.0\schemas"
set "XDG_DATA_DIRS=%CAND_PREFIX%\share"
for /d %%D in ("%CAND_PREFIX%\lib\gdk-pixbuf-2.0\*") do if exist "%%~D\loaders.cache" set "GDK_PIXBUF_MODULE_FILE=%%~D\loaders.cache"
if "%FOUND_PY_DESC%"=="" set "FOUND_PY_DESC=%CAND_BIN%"
"%CAND_BIN%" -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >nul 2>"%PROBE_ERR%"
if errorlevel 1 (
    call :capture_probe_err "%CAND_BIN%"
    set "PATH=%OLD_PATH%"
    set "GI_TYPELIB_PATH=%OLD_GI%"
    set "GSETTINGS_SCHEMA_DIR=%OLD_GSET%"
    set "GDK_PIXBUF_MODULE_FILE=%OLD_PIXBUF%"
    set "XDG_DATA_DIRS=%OLD_XDG%"
    exit /b 0
)
set "SELECTED_PY_MODE=bin"
set "SELECTED_PY_BIN=%CAND_BIN%"
set "SELECTED_MSYS_PREFIX=%CAND_PREFIX%"
if exist "%PROBE_ERR%" del /f /q "%PROBE_ERR%" >nul 2>&1
exit /b 0

:probe_py_launcher
where py >nul 2>&1
if errorlevel 1 exit /b 0
py -3 -c "import sys; print(sys.executable)" >nul 2>nul
if errorlevel 1 exit /b 0
if "%FOUND_PY_DESC%"=="" (
    for /f "usebackq delims=" %%P in (`py -3 -c "import sys; print(sys.executable)" 2^>nul`) do set "FOUND_PY_DESC=%%P"
)
py -3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >nul 2>"%PROBE_ERR%"
if errorlevel 1 (
    call :capture_probe_err "py -3"
    exit /b 0
)
set "SELECTED_PY_MODE=py"
if exist "%PROBE_ERR%" del /f /q "%PROBE_ERR%" >nul 2>&1
exit /b 0

:probe_path_python
where python >nul 2>&1
if errorlevel 1 exit /b 0
python -c "import sys; print(sys.executable)" >nul 2>nul
if errorlevel 1 exit /b 0
if "%FOUND_PY_DESC%"=="" (
    for /f "usebackq delims=" %%P in (`python -c "import sys; print(sys.executable)" 2^>nul`) do set "FOUND_PY_DESC=%%P"
)
python -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')" >nul 2>"%PROBE_ERR%"
if errorlevel 1 (
    call :capture_probe_err "python"
    exit /b 0
)
set "SELECTED_PY_MODE=path"
if exist "%PROBE_ERR%" del /f /q "%PROBE_ERR%" >nul 2>&1
exit /b 0

:capture_probe_err
set "LAST_PROBE_ERR=%~1 check failed"
if not exist "%PROBE_ERR%" exit /b 0
for /f "usebackq delims=" %%E in ("%PROBE_ERR%") do set "LAST_PROBE_ERR=%%E"
exit /b 0

:missing_python
if exist "%PROBE_ERR%" del /f /q "%PROBE_ERR%" >nul 2>&1
call :log_line "ERROR: No working Python 3 interpreter found (checked bundled runtime, MSYS2 ucrt64/mingw64, py -3, python)."
echo.
echo ============================================================================
echo  LibreVM GUI could not start: Python 3 + GTK4/Libadwaita runtime not found.
echo ============================================================================
echo.
echo  Checked:
echo    - %RUNTIME_DIR%\bin\python.exe
echo    - C:\msys64\ucrt64\bin\python.exe
echo    - C:\msys64\mingw64\bin\python.exe
echo    - py -3
echo    - python on PATH
echo.
echo  To run the LibreVM GUI on Windows, reinstall the self-contained LibreVM
echo  Windows installer or install MSYS2 ^(https://www.msys2.org/^) and run:
echo    pacman -S --needed mingw-w64-ucrt-x86_64-python mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita
echo.
echo  CLI mode works right now without GTK4:
echo    "%APP_DIR%\librevm.cmd" --cli --json host-info
echo.
echo  Startup log: "%LOG_FILE%"
echo.
call :maybe_pause
exit /b 1

:missing_gtk
call :log_line "ERROR: Python found (%FOUND_PY_DESC%), but PyGObject/GTK4/Libadwaita is missing. Last error: %LAST_PROBE_ERR%"
if exist "%PROBE_ERR%" (
    call :append_file_to_log "%PROBE_ERR%"
    del /f /q "%PROBE_ERR%" >nul 2>&1
)
echo.
echo ============================================================================
echo  LibreVM GUI could not start: GTK4 / Libadwaita ^(PyGObject^) is missing.
echo ============================================================================
echo.
echo  Detected Python: %FOUND_PY_DESC%
if not "%LAST_PROBE_ERR%"=="" echo  Python error:    %LAST_PROBE_ERR%
echo.
echo  Standard Python for Windows does not bundle GTK4/Libadwaita ^(gi^).
echo  Reinstall the self-contained LibreVM Windows installer, or install MSYS2
echo  ^(https://www.msys2.org/^) and run in MSYS2 UCRT64:
echo    pacman -S --needed mingw-w64-ucrt-x86_64-python mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita
echo.
echo  CLI mode works right now without GTK4:
echo    "%APP_DIR%\librevm.cmd" --cli --json host-info
echo.
echo  Startup log: "%LOG_FILE%"
echo.
call :maybe_pause
exit /b 1

:launch_gui
if "%GSK_RENDERER%"=="" set "GSK_RENDERER=gl"
set "ERR_TMP=%TEMP%\librevm-gui-err-%RANDOM%%RANDOM%.tmp"
if "%SELECTED_PY_MODE%"=="bin" (
    "%SELECTED_PY_BIN%" "%GUI_SCRIPT%"%GUI_ARGS% 2>"%ERR_TMP%"
) else if "%SELECTED_PY_MODE%"=="py" (
    py -3 "%GUI_SCRIPT%"%GUI_ARGS% 2>"%ERR_TMP%"
) else (
    python "%GUI_SCRIPT%"%GUI_ARGS% 2>"%ERR_TMP%"
)
set "GUI_EXIT=%ERRORLEVEL%"

if not "%GUI_EXIT%"=="0" (
    call :log_line "ERROR: LibreVM GUI exited unexpectedly with code %GUI_EXIT%."
    if exist "%ERR_TMP%" call :append_file_to_log "%ERR_TMP%"
    echo.
    echo ============================================================================
    echo  LibreVM GUI exited with an unexpected error ^(exit code %GUI_EXIT%^).
    echo ============================================================================
    echo.
    if exist "%ERR_TMP%" type "%ERR_TMP%"
    echo.
    echo  Startup log: "%LOG_FILE%"
    echo.
    if exist "%ERR_TMP%" del /f /q "%ERR_TMP%" >nul 2>&1
    call :maybe_pause
    exit /b %GUI_EXIT%
)

if exist "%ERR_TMP%" del /f /q "%ERR_TMP%" >nul 2>&1
exit /b 0

:log_line
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
>>"%LOG_FILE%" echo [%DATE% %TIME%] %~1
exit /b 0

:append_file_to_log
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
if exist "%~1" type "%~1" >>"%LOG_FILE%"
exit /b 0

:maybe_pause
if /I "%LIBREVM_NO_PAUSE%"=="1" exit /b 0
pause
exit /b 0
