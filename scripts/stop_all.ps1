# Stop the whole ShopSphere stack (data in Postgres/Mongo/DataHub/Keycloak volumes is kept).
#   -KeepDataHub   leave the DataHub quickstart running
param([switch]$KeepDataHub)
$root = Split-Path -Parent $PSScriptRoot
$agentic = Join-Path $root "agentic"

foreach ($port in 8010, 5000) {       # agent API, moto
    $c = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if ($c) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host "stopped process on :$port" }
}
docker compose -f (Join-Path $agentic "docker-compose.yml") stop
docker compose -f (Join-Path $root "docker-compose.yml") stop
if (-not $KeepDataHub) {
    docker stop datahub-datahub-actions-quickstart-1 datahub-frontend-quickstart-1 datahub-datahub-gms-quickstart-1 `
        datahub-kafka-broker-1 datahub-opensearch-1 datahub-mysql-1 | Out-Null
    Write-Host "DataHub stopped"
}
