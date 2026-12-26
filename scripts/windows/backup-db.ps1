<#
Backs up the database in DATABASE_URL (.env) to backups\fb_automation_<date>.dump
and keeps the newest 14 backups. Needs pg_dump (PostgreSQL client tools) on PATH,
or pass -PgDump "C:\Program Files\PostgreSQL\16\bin\pg_dump.exe".

  powershell -ExecutionPolicy Bypass -File scripts\windows\backup-db.ps1
  Restore:  pg_restore --clean --if-exists --dbname "<DATABASE_URL>" backups\<file>.dump
#>
param([string]$PgDump = "pg_dump", [int]$Keep = 14)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")

# Read DATABASE_URL from .env (quotes stripped, "+driver" removed for pg_dump)
$line = Get-Content (Join-Path $root ".env") | Where-Object { $_ -match '^\s*DATABASE_URL\s*=' } | Select-Object -First 1
if (-not $line) { throw "DATABASE_URL not found in .env" }
$url = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'") -replace '^postgresql\+\w+://', 'postgresql://'

$dir = Join-Path $root "backups"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$file = Join-Path $dir ("fb_automation_{0}.dump" -f (Get-Date -Format "yyyyMMdd_HHmm"))

& $PgDump --format=custom --no-owner --file="$file" --dbname="$url"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed (exit $LASTEXITCODE)" }
Write-Host "Backup written: $file"

Get-ChildItem $dir -Filter "fb_automation_*.dump" | Sort-Object Name -Descending |
    Select-Object -Skip $Keep | ForEach-Object { Remove-Item $_.FullName; Write-Host "Removed old backup: $($_.Name)" }
