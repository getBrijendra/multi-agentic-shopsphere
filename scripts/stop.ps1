# Stop all local data sources. Add -Wipe to also delete the Postgres/Mongo volumes.
param([switch]$Wipe)
$root = Split-Path -Parent $PSScriptRoot

$pidFile = Join-Path $root "logs\moto.pid"
if (Test-Path $pidFile) {
    $procId = [int](Get-Content $pidFile)
    try { Stop-Process -Id $procId -Force -ErrorAction Stop; Write-Host "moto_server stopped" } catch {}
    Remove-Item $pidFile
}

if ($Wipe) {
    docker compose -f (Join-Path $root "docker-compose.yml") down -v
} else {
    docker compose -f (Join-Path $root "docker-compose.yml") stop
}
