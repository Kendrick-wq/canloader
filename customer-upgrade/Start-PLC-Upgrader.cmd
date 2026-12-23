@echo off
setlocal
title PLC BMS Data Console
pushd "%~dp0"
if errorlevel 1 goto launch_error

set "PLC_PYTHON="
set "PLC_PYTHON_ARGS="
where.exe py.exe >nul 2>nul
if errorlevel 1 goto try_python
py.exe -3.12 -c "import sys, sysconfig; sys.exit(sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != 'win-amd64')" >nul 2>nul
if errorlevel 1 goto try_python
set "PLC_PYTHON=py.exe"
set "PLC_PYTHON_ARGS=-3.12"
goto check_dependencies

:try_python
where.exe python.exe >nul 2>nul
if errorlevel 1 goto missing_python
python.exe -c "import sys, sysconfig; sys.exit(sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != 'win-amd64')" >nul 2>nul
if errorlevel 1 goto missing_python
set "PLC_PYTHON=python.exe"

:check_dependencies
if not exist launcher.py goto missing_files
if not exist requirements.txt goto missing_files
if not exist wheels\*.whl goto missing_files
set "PLC_DEPENDENCIES=%CD%\.python-deps"
if defined PYTHONPATH (
    set "PYTHONPATH=%PLC_DEPENDENCIES%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%PLC_DEPENDENCIES%"
)
"%PLC_PYTHON%" %PLC_PYTHON_ARGS% -c "import openpyxl, paramiko, sys, xlrd, h2, mega_read_pb2; sys.exit((paramiko.__version__, openpyxl.__version__, xlrd.__version__) != ('5.1.0', '3.1.5', '2.0.2'))" >nul 2>nul
if not errorlevel 1 goto run_upgrader

echo Preparing application dependencies. This step runs once.
"%PLC_PYTHON%" %PLC_PYTHON_ARGS% -m pip install --disable-pip-version-check --no-index --find-links "%CD%\wheels" --only-binary=:all: --upgrade --target "%PLC_DEPENDENCIES%" -r requirements.txt
if errorlevel 1 goto dependencies_error

:run_upgrader
echo Starting PLC BMS Data Console...
if /I "%~1"=="--startup-check" (
    "%PLC_PYTHON%" %PLC_PYTHON_ARGS% launcher.py --startup-check
    if errorlevel 1 goto launch_error
    popd
    exit /b 0
)
"%PLC_PYTHON%" %PLC_PYTHON_ARGS% launcher.py
if errorlevel 1 goto launch_error
popd
exit /b 0

:missing_python
echo Python 3.12 for Windows x64 was not found. Ask your IT team for an approved installation.
goto failed

:missing_files
echo Application files are missing. Extract the entire ZIP, then reopen this file from the extracted folder.
goto failed

:dependencies_error
echo Could not prepare the bundled SSH dependencies. Check the errors above.
goto failed

:launch_error
echo The upgrader could not start. Check the error above and the startup log at:
echo "%LOCALAPPDATA%\PLC-BMS-Data-Console\startup.log"

:failed
if /I not "%~1"=="--startup-check" pause
popd
exit /b 1
