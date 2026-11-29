@echo off
rem glance installer for Windows - see scripts\install.ps1 for what it does.
rem Usage: install.cmd [-Model 2b/4b/8b/30b] [-Cpu] [-NoStartup] [-Yes]
rem        install.cmd -Update      (latest glance, keeps your model and settings)
rem        install.cmd -Uninstall
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
if errorlevel 1 (
  echo.
  echo Install did not finish. Fix the message above and run install.cmd again.
)
if "%~1"=="" pause
