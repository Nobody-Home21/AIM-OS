@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0Build-Image-Wizard.ps1"
if errorlevel 1 pause
