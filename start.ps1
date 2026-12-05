# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Starts the GaiaTree dashboard on this computer only (127.0.0.1).
# It reads launch.json (written by install.ps1): the exact Python and the port that setup found. Without it, it uses "python" and port 8940.
# Windows PowerShell 5.1 compatible. start.cmd calls this file.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $here
if (-not (Test-Path -LiteralPath "jobs")) { New-Item -ItemType Directory -Path "jobs" | Out-Null }
$py = "python"; $port = 8940
$lf = Join-Path $here "launch.json"
if (Test-Path -LiteralPath $lf) {
  try {
    $l = [System.IO.File]::ReadAllText($lf, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
    if ($l.python) { $py = [string]$l.python }
    if ($l.port) { $port = [int]$l.port }
  } catch { Write-Host "launch.json could not be read, so this uses python and port 8940. Run install.ps1 again to write it." }
}
& $py "dashboard\server.py" --jobs jobs --port $port --open
exit $LASTEXITCODE
