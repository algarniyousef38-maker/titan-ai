@echo off
rem Double-click to start TITAN CAPITAL AI locally (Docker, PAPER mode). See start-titan.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-titan.ps1" %*
pause
