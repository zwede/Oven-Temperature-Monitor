@echo off
setlocal
cd /d "%~dp0.."
python -m pip install -r client\requirements-build.txt
if errorlevel 1 exit /b %errorlevel%
python -m unittest discover -s client\tests -t . -v
if errorlevel 1 exit /b %errorlevel%
python -m PyInstaller --noconfirm --clean client\OvenTemperatureMonitor.spec
if errorlevel 1 exit /b %errorlevel%
echo Built dist\OvenTemperatureMonitor.exe
