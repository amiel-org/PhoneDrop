@echo off
cd /d "%~dp0"
start "" python.exe "%~dp0run.py" --hide-console
