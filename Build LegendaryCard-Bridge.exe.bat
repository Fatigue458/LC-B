@echo off
rem Rebuilds LegendaryCard-Bridge.exe (one file, one window) from moza_bridge_app.py, moza_osc_bridge.py, bridge_theme.py and bridge_art.py.
rem Needs the build environment in .build_venv (python -m venv .build_venv, then
rem .build_venv\Scripts\python.exe -m pip install pyinstaller pysdl2 pysdl2-dll).
cd /d "%~dp0"
".build_venv\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --windowed --name LegendaryCard-Bridge --distpath . --workpath .build\work --specpath .build --icon "%~dp0LegendaryCard-Bridge.ico" --collect-all sdl2dll --hidden-import sdl2 --hidden-import sdl2.ext moza_bridge_app.py
if errorlevel 1 (echo Build failed - see the messages above.) else (echo Built LegendaryCard-Bridge.exe)
pause
