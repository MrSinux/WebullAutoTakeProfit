@echo off
rem Double-click to run the Webull auto take-profit.
cd /d "%~dp0"
python autotp.py %*
pause
