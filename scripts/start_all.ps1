# Start the whole ShopSphere stack after a reboot:
#   Docker Desktop -> DataHub quickstart -> Postgres/Mongo -> Keycloak/OPA -> moto S3 (+ reseed) -> agent API/UI
# Usage (from anywhere):  powershell -ExecutionPolicy Bypass -File D:\TechyHutDocs\Demos\shopsphere\scripts\start_all.ps1
$ErrorActionPreference = "Continue"
$root    = Split-Path -Parent $PSScriptRoot                 # ...\shopsphere
$agentic = Join-Path $root "agentic"
$seedPy  = Join-Path $root "..\.venv\Scripts\python.exe"    # venv with seeders + DataHub CLI
$agentPy = Join-Path $agentic ".venv\Scripts"
$logs    = Join-Path $root "logs"
New-Item -ItemType Directory -Force $logs, (Join-Path $agentic "logs") | Out-Null

function Step($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }
function Test-Port($port) { [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) }
function Wait-Http($url, $seconds, $name) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try { $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5; if ($r.StatusCode -lt 500) { Write-Host "   $name is up"; return $true } } catch {}
        Start-Sleep -Seconds 3
    }
    Write-Host "   $name did not come up within $seconds s ($url)" -ForegroundColor Yellow
    return $false
}

# 1. Docker Desktop -------------------------------------------------------------------------
Step "Docker Desktop"
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Start-Process "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    Write-Host "   starting Docker Desktop..."
    $deadline = (Get-Date).AddMinutes(4)
    do { Start-Sleep -Seconds 5; docker info *> $null } while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $deadline)
    if ($LASTEXITCODE -ne 0) { Write-Host "   Docker did not start; aborting." -ForegroundColor Red; exit 1 }
}
Write-Host "   Docker is running"

# 2. DataHub quickstart (existing containers; infra first, then GMS/frontend) ---------------
Step "DataHub (quickstart)"
$infra = "datahub-mysql-1", "datahub-opensearch-1", "datahub-kafka-broker-1"
docker start $infra | Out-Null
Start-Sleep -Seconds 10
docker start datahub-system-update-quickstart-1 | Out-Null
docker start datahub-datahub-gms-quickstart-1 datahub-frontend-quickstart-1 datahub-datahub-actions-quickstart-1 | Out-Null

# 3. Data sources: Postgres (CRM) + MongoDB (Digital) ---------------------------------------
Step "Postgres + MongoDB"
docker compose -f (Join-Path $root "docker-compose.yml") up -d --wait

# 4. Governance: Keycloak + OPA -------------------------------------------------------------
Step "Keycloak + OPA (Keycloak takes ~1-2 min)"
docker compose -f (Join-Path $agentic "docker-compose.yml") up -d --wait

# 5. S3 mock (moto keeps data in memory -> reseed the bucket every start) --------------------
Step "S3 mock (moto) + reseed data lake"
if (-not (Test-Port 5000)) {
    $p = Start-Process -FilePath (Join-Path $root "..\.venv\Scripts\moto_server.exe") -ArgumentList "-H", "127.0.0.1", "-p", "5000" `
        -RedirectStandardOutput (Join-Path $logs "moto.out.log") -RedirectStandardError (Join-Path $logs "moto.err.log") `
        -WindowStyle Hidden -PassThru
    $p.Id | Out-File -Encoding ascii (Join-Path $logs "moto.pid")
    Start-Sleep -Seconds 3
}
Push-Location $root
& $seedPy seed\seed_s3.py
Pop-Location

# 6. Wait for DataHub GMS (the agents read the context graph from it) ------------------------
Step "Waiting for DataHub GMS"
Wait-Http "http://localhost:8080/health" 300 "DataHub GMS" | Out-Null

# 7. Agent API + chat UI --------------------------------------------------------------------
Step "Agent API + UI (uvicorn :8010)"
if (-not (Test-Port 8010)) {
    $p = Start-Process -FilePath (Join-Path $agentPy "uvicorn.exe") -ArgumentList "app.server:app", "--host", "127.0.0.1", "--port", "8010" `
        -WorkingDirectory $agentic -RedirectStandardOutput (Join-Path $agentic "logs\server.out.log") `
        -RedirectStandardError (Join-Path $agentic "logs\server.err.log") -WindowStyle Hidden -PassThru
    $p.Id | Out-File -Encoding ascii (Join-Path $agentic "logs\server.pid")
}
Wait-Http "http://127.0.0.1:8010/api/personas" 90 "Agent API" | Out-Null

# 8. Health summary -------------------------------------------------------------------------
Step "Health"
try { (Invoke-RestMethod http://127.0.0.1:8010/api/health -TimeoutSec 30) | Format-List } catch { Write-Host "   health check failed: $_" -ForegroundColor Yellow }

Write-Host @"

URLs
  Chat UI (agents) : http://localhost:8010          personas alice/farah/carlos/sam/mia, password Passw0rd!
  DataHub          : http://localhost:9002          datahub / datahub
  Keycloak admin   : http://localhost:8180/admin    admin / admin
  OPA              : http://localhost:8181/v1/policies
  S3 mock (moto)   : http://127.0.0.1:5000/moto-api/
"@
