@echo off
rem SPDX-License-Identifier: Apache-2.0
rem Copyright 2026 GaiaMP Holdings LLC
rem Starts the GaiaTree dashboard on this computer only (127.0.0.1). Run install.ps1 once first: it writes launch.json with the exact Python and port it found, and start.ps1 reads it.
cd /d "%~dp0"
if not exist jobs mkdir jobs
if exist launch.json (powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1") else (python dashboard\server.py --jobs jobs --port 8940 --open)
if errorlevel 1 pause
