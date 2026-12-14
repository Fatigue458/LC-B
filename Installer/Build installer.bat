@echo off
rem Builds ..\dist\LegendaryCard-Bridge-Setup-<version>.exe from LegendaryCard-Bridge.iss (needs Inno Setup 6).
rem Rebuild LegendaryCard-Bridge.exe first ("..\Build LegendaryCard-Bridge.exe.bat") if the bridge code changed.
cd /d "%~dp0"
set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
"%ISCC%" LegendaryCard-Bridge.iss
if errorlevel 1 (echo Build failed - see the messages above.) else (echo Built the installer in ..\dist)
pause
