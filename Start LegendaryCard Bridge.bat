@echo off
setlocal
title Moza to VRChat OSC bridge
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found on this PC.
    echo Install Python 3 from https://www.python.org/downloads/ and tick
    echo "Add python.exe to PATH" in the installer, then start this file again.
    echo.
    pause
    exit /b 1
)

rem Force feedback needs two extra Python packages (pysdl2 and pysdl2-dll). They are
rem installed once into a private environment in the .venv folder next to this file.
rem If that fails (no internet, ...) the bridge still runs, just without force feedback.
set "VENV=%~dp0.venv"
set "VPY=%~dp0.venv\Scripts\python.exe"
set "MARK=%~dp0.venv\ffb_install_failed.txt"
set "PY=python"

if exist "%VPY%" goto venv_ready
echo First start: setting up force feedback support (one time only).
echo   Creating a private Python environment in "%VENV%" ...
python -m venv "%VENV%"
if errorlevel 1 goto venv_failed

:venv_ready
"%VPY%" -c "import sys" >nul 2>nul
if errorlevel 1 goto venv_failed
set "PY=%VPY%"
"%VPY%" -c "import sdl2" >nul 2>nul
if not errorlevel 1 goto run
if exist "%MARK%" goto ffb_skipped
echo   Installing pysdl2 and pysdl2-dll (SDL2, used for force feedback) from PyPI ...
"%VPY%" -m pip install --disable-pip-version-check --timeout 15 --retries 1 pysdl2 pysdl2-dll
if errorlevel 1 goto pip_failed
"%VPY%" -c "import sdl2" >nul 2>nul
if errorlevel 1 goto pip_failed
echo   Force feedback support installed.
echo.
goto run

:pip_failed
echo   Could not install them (no internet?) - the bridge runs without force feedback.
echo   To try again, delete "%MARK%" and start this file again.
echo pip install of pysdl2 pysdl2-dll failed> "%MARK%"
echo.
goto run

:ffb_skipped
echo Note: force feedback libraries are not installed (an earlier attempt failed).
echo   To try again, delete "%MARK%" and start this file again.
goto run

:venv_failed
echo   Could not use "%VENV%" - running without force feedback.
echo   (Delete that folder to have it set up again on the next start.)
set "PY=python"

:run
rem Anything typed after the file name is passed on, e.g.  "Start LegendaryCard Bridge.bat" --calibrate
"%PY%" "%~dp0moza_osc_bridge.py" %*
if errorlevel 1 (
    echo.
    echo The bridge stopped with an error - see the message above.
    pause
)
endlocal
