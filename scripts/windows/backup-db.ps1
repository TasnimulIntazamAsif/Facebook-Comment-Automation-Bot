<#
Backs up the database in DATABASE_URL (.env) to backups\fb_automation_<date>.dump
and keeps the newest 14 backups. Uses pg_dump from PATH (or -PgDump <path>); if it
isn't installed, runs pg_dump from the official PostgreSQL Docker image instead
(-PgImage, default postgres:18-alpine; pg_dump must be the server's version or newer).

  powershell -ExecutionPolicy Bypass -File scripts\windows\backup-db.ps1
  Restore:  pg_restore --clean --if-exists --dbname "<DATABASE_URL>" backups\<file>.dump
#>
param([string]$PgDump = "pg_dump", [string]$PgImage = "postgres:18-alpine", [int]$Keep = 14)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")

# Read DATABASE_URL from .env (quotes stripped, "+driver" removed for pg_dump)
$line = Get-Content (Join-Path $root ".env") | Where-Object { $_ -match '^\s*DATABASE_URL\s*=' } | Select-Object -First 1
if (-not $line) { throw "DATABASE_URL not found in .env" }
$url = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'") -replace '^postgresql\+\w+://', 'postgresql://'

$dir = Join-Path $root "backups"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$file = Join-Path $dir ("fb_automation_{0}.dump" -f (Get-Date -Format "yyyyMMdd_HHmm"))

if (Get-Command $PgDump -ErrorAction SilentlyContinue) {
    & $PgDump --format=custom --no-owner --file="$file" --dbname="$url"
} elseif (Get-Command docker -ErrorAction SilentlyContinue) {
    Write-Host "pg_dump not installed; using $PgImage in Docker"
    $name = Split-Path $file -Leaf
    docker run --rm -v "${dir}:/backup" $PgImage pg_dump --format=custom --no-owner --file="/backup/$name" --dbname="$url"
} else {
    throw "Neither pg_dump nor Docker is available. Install the PostgreSQL command line tools."
}
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed (exit $LASTEXITCODE)" }
Write-Host "Backup written: $file"

Get-ChildItem $dir -Filter "fb_automation_*.dump" | Sort-Object Name -Descending |
    Select-Object -Skip $Keep | ForEach-Object { Remove-Item $_.FullName; Write-Host "Removed old backup: $($_.Name)" }
