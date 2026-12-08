@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "bindingPython=.venv\Scripts\python.exe"
if not exist "%bindingPython%" set "bindingPython=python"
"%bindingPython%" -m film_share.binding_supervisor --stop %*
set "bindingExitCode=%ERRORLEVEL%"
popd
if not "%bindingExitCode%"=="0" if "%~1"=="" pause
exit /b %bindingExitCode%
