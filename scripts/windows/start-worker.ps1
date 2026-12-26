# Start the background worker that runs campaigns. Used by the auto-start task; you can also run it by hand.
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
# give the web server a moment to apply database migrations first
Start-Sleep -Seconds 15
& $python worker.py
