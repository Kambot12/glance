@echo off
rem Start glance with the floating panel and the local model.
rem Extra arguments are passed through, e.g.  glance.cmd --no-hotkeys
cd /d "%~dp0"
".venv\Scripts\python.exe" main.py --hud --processor openai %*
