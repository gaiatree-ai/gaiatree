# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree setup for Windows. Checks this computer, picks a local model, writes settings.json and starts the dashboard.
# Run from the GaiaTree folder:  powershell -ExecutionPolicy Bypass -File install.ps1
# What it does: it checks Python, Claude Code, your memory and graphics card and the local model server; it asks before it pulls a model (ollama pull);
# it writes two files in this folder (settings.json, launch.json; start.ps1 reads launch.json) and creates the jobs folder; then it starts the dashboard and opens the page once the server answers.
# It installs nothing else. It never needs administrator rights.
param(
  [int]$Port = 8940,
  [string]$Runtime = "",      # "lemonade" or "ollama"; empty = use the one that is running (Lemonade first)
  [string]$Model = "",        # empty = pick by this computer's memory
  [string]$ModelHost = "",    # the model server's address, for example http://192.168.1.20:11434; empty = look on this computer
  [string]$Python = "",       # the full path of the Python to use (3.10 or newer); empty = look for one
  [double]$MemoryGb = 0,      # this computer's memory in GB, used only when Windows will not tell (a restricted account); empty = read it
  [double]$VideoMemoryGb = 0, # the graphics card's memory in GB, used only when it cannot be read; empty = read it
  [switch]$NoStart
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
function Say($t) { Write-Host $t }
function Good($t) { Write-Host ("  ok    " + $t) -ForegroundColor Green }
function Miss($t) { Write-Host ("  need  " + $t) -ForegroundColor Yellow }
function Get-Json($url) { try { return Invoke-RestMethod -Uri $url -TimeoutSec 3 } catch { return $null } }

Say "GaiaTree setup"
Say ""
Say "1. This computer"
$ok = $true

# Python 3.10 or newer (the program uses only the standard library). Every candidate is really run: a Store shortcut that does nothing, or an old version, is skipped.
$py = $null; $pyVer = ""
$cands = @(
  @{ exe = "python"; pre = @() },
  @{ exe = "py"; pre = @("-3") },
  @{ exe = "python3"; pre = @() }
)
if ($Python) { $cands = @(@{ exe = $Python; pre = @() }) }   # -Python given: only that one is tried, so a wrong path is named and not quietly replaced
foreach ($c in $cands) {
  if ($py) { break }
  if (-not (Get-Command $c.exe -ErrorAction SilentlyContinue)) { continue }
  try {
    # Python prints plain ASCII JSON (json.dumps escapes any non-ASCII character), so a path with such a character survives the pipe whatever the console code page is
    $args2 = @($c.pre) + @("-c", "import sys, json; print(json.dumps({'exe': sys.executable, 'v': '%d.%d' % sys.version_info[:2]}))")
    $out = @(& $c.exe @args2 2>$null)
    if ($LASTEXITCODE -ne 0 -or $out.Count -lt 1) { continue }
    $info = ($out -join "`n") | ConvertFrom-Json
    $exe = ([string]$info.exe).Trim(); $v = ([string]$info.v).Trim(); $parts = $v.Split(".")
    if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10 -and (Test-Path $exe)) { $py = $exe; $pyVer = $v }
  } catch { }
}
if ($py) { Good "Python $pyVer ($py)" }
elseif ($Python) { Miss "the Python you gave with -Python ($Python) did not run, or is older than 3.10. Check the path, or leave -Python out to let setup look for one."; $ok = $false }
else { Miss "Python 3.10 or newer that really runs: https://www.python.org/downloads/"; $ok = $false }

# Claude Code (your own sign-in; used only when you build or fix a job)
$canBuild = $false
$cl = Get-Command claude -ErrorAction SilentlyContinue
if ($cl) {
  Good ("Claude Code " + (& claude --version))
  try { $st = (& claude auth status 2>$null) | Out-String | ConvertFrom-Json; if ($st.loggedIn) { $canBuild = $true; Good "Claude Code is signed in" } else { Miss "sign in to Claude Code (run: claude), which building and fixing a job needs" } } catch { Miss "could not tell whether Claude Code is signed in (run: claude auth status)" }
} else { Miss "Claude Code, for the build step: https://claude.com/claude-code  (running a finished job does not need it)" }

# Memory and graphics card. A restricted Windows account can refuse these queries: that never stops setup. The numbers given with -MemoryGb and -VideoMemoryGb are used then, else the pick below assumes the middle model.
$ramGb = 0; $vramGb = 0; $gpuName = ""; $hwNote = ""
try { $ramGb = [math]::Round((Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).TotalPhysicalMemory / 1GB) } catch { $hwNote = "this computer's memory could not be read (" + $_.Exception.Message.Trim() + ")" }
$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($smi) {
  try {
    foreach ($line in (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits)) {
      $f = $line.Split(","); $gb = [math]::Round([int]$f[1].Trim() / 1024, 1)
      if ($gb -gt $vramGb) { $vramGb = $gb; $gpuName = $f[0].Trim() }
    }
  } catch { }
}
if (-not $gpuName) {
  try {
    $vc = Get-CimInstance Win32_VideoController -ErrorAction Stop | Sort-Object AdapterRAM -Descending | Select-Object -First 1
    if ($vc) { $gpuName = $vc.Name }   # Windows under-reports memory above 4 GB here, so it is not used for the pick
  } catch { }
}
if ($MemoryGb -gt 0) { $ramGb = [math]::Round($MemoryGb) }
if ($VideoMemoryGb -gt 0) { $vramGb = $VideoMemoryGb }
$hwKnown = ($ramGb -gt 0)
if (-not $hwKnown) { Miss ("the hardware could not be read: " + $hwNote + ". Setup goes on and picks the middle-sized model (4b). To choose for your card, run this again with -MemoryGb <GB of memory> and -VideoMemoryGb <GB on the graphics card>, or with -Model <a model you have>.") }
elseif ($vramGb -gt 0) { Good "$ramGb GB of memory, $gpuName with $vramGb GB" }
else { Good "$ramGb GB of memory, graphics card: $gpuName (its memory could not be read; the pick below assumes processor and memory only)" }

Say ""
Say "2. Local model server"
$lemonUrl = $null; $ollamaUrl = $null; $ollamaTags = $null
if ($ModelHost) {
  $base = $ModelHost.TrimEnd("/")
  if ($base -notmatch "^https?://") { $base = "http://" + $base }
  $t = Get-Json "$base/api/tags"
  if ($t -and ((-not $Runtime) -or $Runtime -eq "ollama")) { $ollamaUrl = $base; $ollamaTags = $t; if (-not $Runtime) { $Runtime = "ollama" } }
  elseif (Get-Json "$base/v1/models") { $lemonUrl = $base; if (-not $Runtime) { $Runtime = "lemonade" } }
  if (-not $ollamaUrl -and -not $lemonUrl) { Miss "no model server answers at $base (tried the Ollama and the OpenAI-style addresses). Check the address and that the server is running."; $ok = $false }
  else { Good "model server at $base ($Runtime). Note: every local model call will go to that address." }
} else {
  foreach ($p in @(13305, 8000)) { if (-not $lemonUrl) { if (Get-Json "http://127.0.0.1:$p/v1/health") { $lemonUrl = "http://127.0.0.1:$p" } } }
  $ollamaTags = Get-Json "http://127.0.0.1:11434/api/tags"
  if ($ollamaTags) { $ollamaUrl = "http://127.0.0.1:11434" }
  if ($lemonUrl) { Good "Lemonade is running at $lemonUrl" } else { Say "  -     Lemonade is not running (https://github.com/lemonade-sdk/lemonade)" }
  if ($ollamaUrl) { Good "Ollama is running at $ollamaUrl" } else { Say "  -     Ollama is not running (https://ollama.com)" }
  if (-not $Runtime) { if ($lemonUrl) { $Runtime = "lemonade" } elseif ($ollamaUrl) { $Runtime = "ollama" } }
  if (-not $Runtime) { Miss "a local model server. Install and start Lemonade or Ollama, or give its address with -ModelHost, then run this again."; $ok = $false }
  if ($Runtime -eq "lemonade" -and -not $lemonUrl) { Miss "Lemonade was asked for but is not running."; $ok = $false }
  if ($Runtime -eq "ollama" -and -not $ollamaUrl) { Miss "Ollama was asked for but is not running."; $ok = $false }
}
if (-not $ok) { Say ""; Say "Fix the lines marked need, then run this again."; exit 1 }

Say ""
Say "3. Model"
# A rough pick: the 9B on a graphics card with 8 GB or more, the 4B on a smaller card or on processor and memory only. It is a starting point, not a measurement of fit.
$size = "4b"
if ($vramGb -ge 7.5) { $size = "9b" }
if ($hwKnown -and $vramGb -lt 3.5 -and $ramGb -lt 12) { $size = "2b" }   # with the hardware unknown the 4b stays
$new = [ordered]@{}
if ($Runtime -eq "ollama") {
  $host2 = $ollamaUrl
  $names = @($ollamaTags.models | ForEach-Object { $_.name })
  if (-not $Model) { $Model = @{ "9b" = "qwen3.5:9b-q4_K_M"; "4b" = "qwen3.5:4b"; "2b" = "qwen3.5:2b" }[$size] }
  if ($names -contains $Model) { Good "$Model is installed" }
  else {
    Miss "$Model is not installed in Ollama."
    if ($ModelHost -and $ModelHost -notmatch "127\.0\.0\.1|localhost") { Say "  The server is on another computer: pull the model there, or run this again with -Model <a model it has>. Installed: $($names -join ', ')" }
    else {
      $a = Read-Host "  Pull it now with 'ollama pull $Model'? This downloads the model to this computer. Ollama keeps its models in its own folder (.ollama\models under your user profile, or wherever OLLAMA_MODELS points), not in this program's folder. (y/n)"
      if ($a -eq "y") { & ollama pull $Model } else { Say "  Pull it later, or run this again with -Model <a model you have>. Installed: $($names -join ', ')" }
    }
  }
  $new.runtime = "ollama"; $new.host = $host2; $new.model = $Model
  $have = @((Get-Json "$host2/api/tags").models | ForEach-Object { $_.name })
} else {
  $host2 = $lemonUrl
  $ids = @((Get-Json "$host2/v1/models").data | ForEach-Object { $_.id })
  if (-not $Model) {
    $Model = $ids | Where-Object { $_ -match "(?i)qwen" -and $_ -match "(?i)$size" } | Select-Object -First 1
    if (-not $Model) { $Model = $ids | Where-Object { $_ -match "(?i)$size" } | Select-Object -First 1 }
  }
  if (-not $Model) {
    Miss "no $size model found in Lemonade. Models it has: $($ids -join ', ')"
    $Model = Read-Host "  Type the name of the model to use (pull one first with Lemonade if the list is empty)"
  } else { Good "$Model (Lemonade)" }
  $new.runtime = "openai"; $new.host = $host2; $new.model = $Model
  $have = $ids
}
# the final name must really be on the server before this says ready
$modelPresent = ($have -contains $Model)
if ($modelPresent) { Good "the model $Model is on the server" } else { Miss "the model $Model is NOT on the server yet, so GaiaTree cannot run a card. Installed: $($have -join ', ')" }

# settings.json: merged into the one that is there. Your other settings stay; the two limits that keep a Claude pass bounded are kept, or set to 3 dollars and 200 steps when missing.
$sf = Join-Path $here "settings.json"
$settings = [ordered]@{}
if (Test-Path $sf) {
  Copy-Item $sf ($sf + ".before-setup") -Force
  try { $old = [System.IO.File]::ReadAllText($sf, [System.Text.Encoding]::UTF8) | ConvertFrom-Json; foreach ($p in $old.PSObject.Properties) { $settings[$p.Name] = $p.Value } } catch { Say "  (the old settings.json could not be read, so it was kept as settings.json.before-setup and a fresh one was written)" }
}
foreach ($k in $new.Keys) { $settings[$k] = $new[$k] }
if (-not $settings.Contains("window")) { $settings["window"] = 4096 }
if (-not $settings.Contains("claude_model")) { $settings["claude_model"] = "sonnet" }
if (-not $settings.Contains("fix_rounds")) { $settings["fix_rounds"] = 3 }
if (-not $settings.Contains("auto_validate")) { $settings["auto_validate"] = $true }
$usd = 0.0; if (-not ($settings.Contains("claude_max_usd") -and [double]::TryParse([string]$settings["claude_max_usd"], [ref]$usd) -and $usd -gt 0)) { $settings["claude_max_usd"] = 3 }
$stp = 0; if (-not ($settings.Contains("max_steps") -and [int]::TryParse([string]$settings["max_steps"], [ref]$stp) -and $stp -gt 0)) { $settings["max_steps"] = 200 }
$mn = 0.0; if (-not ($settings.Contains("claude_max_minutes") -and [double]::TryParse([string]$settings["claude_max_minutes"], [ref]$mn) -and $mn -gt 0)) { $settings["claude_max_minutes"] = 45 }
[System.IO.File]::WriteAllText($sf, ($settings | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))   # UTF-8 without a byte order mark: every character of a path or name is kept
Good "settings.json written ($($settings.runtime), $($settings.model); limits per Claude pass: $($settings.claude_max_usd) dollars and $($settings.claude_max_minutes) minutes, $($settings.max_steps) steps per run)"

# launch.json: the exact interpreter and port, so a restart does the same as this run (start.cmd calls start.ps1, which reads this file)
$jobs = Join-Path $here "jobs"
if (-not (Test-Path $jobs)) { New-Item -ItemType Directory -Path $jobs | Out-Null }
$launch = [ordered]@{ python = $py; port = $Port }
[System.IO.File]::WriteAllText((Join-Path $here "launch.json"), ($launch | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))
$oldCmd = Join-Path $here "launch.cmd"; if (Test-Path $oldCmd) { Remove-Item $oldCmd -Force }   # an earlier setup wrote this; start.ps1 replaced it
Good "launch.json written (python: $py, port: $Port); start.cmd runs start.ps1, which uses it"

Say ""
Say "Summary"
if ($modelPresent) { Good "ready to run: a finished job can run now (Python, the model server and the model are there)" } else { Miss "not ready to run: the model is not on the server (see above)" }
if ($canBuild) { Good "ready to build: Claude Code is installed and signed in" } else { Miss "not ready to build: Claude Code is missing or not signed in (see above). Running finished jobs does not need it." }

Say ""
if ($NoStart) {
  if ($modelPresent) { Say "Done. Start the dashboard with start.cmd"; exit 0 }
  Say "Done, but not ready to run: the model is not on the server (see above). Start the dashboard with start.cmd once it is."; exit 2   # a non-zero exit code, so a script that calls this can tell
}
Say "4. Starting the dashboard at http://127.0.0.1:$Port  (the page opens when the server answers; close this window to stop it)"
& $py (Join-Path $here "dashboard\server.py") --jobs $jobs --port $Port --open
if (-not $modelPresent) { exit 2 }   # the dashboard has stopped, and the model was never on the server: a non-zero exit code here too, so a script that calls this can tell
