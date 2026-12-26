# Start the web server (http://localhost:8000). Used by the auto-start task; you can also run it by hand.
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
& $python -m alembic upgrade head
& $python main.py
