# Start all local data sources: Postgres + MongoDB (Docker) and the S3 mock (moto_server).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "..\.venv\Scripts"
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null

docker compose -f (Join-Path $root "docker-compose.yml") up -d --wait

$listening = Get-NetTCPConnection -State Listen -LocalPort 5000 -ErrorAction SilentlyContinue
if ($listening) {
    Write-Host "moto_server already listening on :5000"
} else {
    $p = Start-Process -FilePath (Join-Path $py "moto_server.exe") -ArgumentList "-H", "127.0.0.1", "-p", "5000" `
        -RedirectStandardOutput (Join-Path $root "logs\moto.out.log") `
        -RedirectStandardError (Join-Path $root "logs\moto.err.log") `
        -WindowStyle Hidden -PassThru
    $p.Id | Out-File -Encoding ascii (Join-Path $root "logs\moto.pid")
    Write-Host "moto_server (S3 mock) started, pid $($p.Id), http://127.0.0.1:5000  (dashboard: /moto-api/)"
}
