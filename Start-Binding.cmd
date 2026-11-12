@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-Binding.ps1" %*
set "bindingExitCode=%ERRORLEVEL%"
if not "%bindingExitCode%"=="0" if "%~1"=="" pause
exit /b %bindingExitCode%
