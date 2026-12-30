<#
Nahdi RAG - Live Production Smoke Test (API, Auth, Caddy HTTPS, ARQ, Monitoring, Backup)
#>
[CmdletBinding()]
param([switch]$SkipBackup)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Continue"

function Get-DotEnvVal([string]$Key, [string]$Default = "") {
    if (Test-Path ".env") {
        $m = Select-String -Path ".env" -Pattern "^\s*$Key\s*=\s*(.+)$" | Select-Object -Last 1
        if ($m) { return $m.Matches[0].Groups[1].Value.Trim().Trim('"', "'") }
    }
    return $Default
}

$failed = 0
function Assert-Check([string]$Name, [bool]$Condition, [string]$Detail) {
    if ($Condition) {
        Write-Host "[PASS] $Name - $Detail" -ForegroundColor Green
    } else {
        Write-Host "[FAIL] $Name - $Detail" -ForegroundColor Red
        $script:failed++
    }
}

Write-Host "`n=== Running Live Nahdi RAG Production Smoke Tests ===" -ForegroundColor Cyan

# 1) API Liveness
$liveCode = (& curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:8000/api/v1/health/live")
Assert-Check "API Liveness" ($liveCode -eq "200") "HTTP $liveCode"

# 2) API Readiness (verifies API authenticated to Qdrant, Redis & Postgres)
$readyOk = $false
$readyDetail = "unreachable"
try {
    $readyResp = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/health/ready" -TimeoutSec 5
    $readyOk = ($readyResp.status -eq "ready")
    $d = $readyResp.dependencies
    $readyDetail = "status=$($readyResp.status), qdrant=$($d.qdrant), postgres=$($d.postgres), redis=$($d.redis)"
} catch { $readyDetail = $_.Exception.Message }
Assert-Check "API Readiness & DB Auth" $readyOk $readyDetail

# 3) Qdrant rejects unauthenticated requests
$qNoAuth = (& curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:6333/collections")
Assert-Check "Qdrant Auth Enforced" ($qNoAuth -in @("401", "403")) "Unauthenticated HTTP $qNoAuth"

# 4) Caddy HTTPS proxy & /metrics external block (403)
$caddyPortRaw = (& docker port nahdi-caddy-proxy 443/tcp 2>$null | Select-Object -First 1)
$caddyPort = if ($caddyPortRaw) { ($caddyPortRaw -replace '^.*:', '').Trim() } else { "443" }
$caddyBase = if ($caddyPort -eq "443") { "https://localhost" } else { "https://localhost:$caddyPort" }

$caddyLive = (& curl.exe -sk -o NUL -w "%{http_code}" "$caddyBase/api/v1/health/live")
Assert-Check "Caddy HTTPS Proxy" ($caddyLive -eq "200") "$caddyBase/api/v1/health/live -> HTTP $caddyLive"

$caddyMetrics = (& curl.exe -sk -o NUL -w "%{http_code}" "$caddyBase/metrics")
Assert-Check "Caddy Blocks /metrics" ($caddyMetrics -eq "403") "$caddyBase/metrics -> HTTP $caddyMetrics (expected 403)"

# 5) ARQ Worker container + Queue status endpoint
$workerRunning = ((& docker inspect -f "{{.State.Running}}" nahdi-arq-worker 2>$null) -eq "true")
Assert-Check "ARQ Worker Container" $workerRunning "nahdi-arq-worker running=$workerRunning"

$adminKey = Get-DotEnvVal "ADMIN_API_KEY" ""
$headers = if ($adminKey) { @{ "X-API-Key" = $adminKey } } else { @{} }
$arqOk = $false
$arqDetail = "failed"
try {
    $jobResp = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/ingest/jobs/smoke_probe_0001" -Headers $headers -TimeoutSec 5
    $arqOk = ($jobResp.status -eq "not_found")
    $arqDetail = "queue reachable (probe status=$($jobResp.status))"
} catch { $arqDetail = $_.Exception.Message }
Assert-Check "ARQ Queue Endpoint" $arqOk $arqDetail

# 6) Monitoring Stack (if running)
$promRunning = ((& docker inspect -f "{{.State.Running}}" nahdi-prometheus 2>$null) -eq "true")
if ($promRunning) {
    $promOk = $false
    $promDetail = "target not up yet"
    for ($i = 0; $i -lt 5; $i++) {
        try {
            $targets = Invoke-RestMethod -Uri "http://127.0.0.1:9090/api/v1/targets" -TimeoutSec 4
            $apiTarget = $targets.data.activeTargets | Where-Object { $_.labels.job -eq "nahdi-rag-api" } | Select-Object -First 1
            if ($apiTarget -and $apiTarget.health -eq "up") {
                $promOk = $true
                $promDetail = "nahdi-rag-api target is UP"
                break
            }
        } catch {}
        Start-Sleep -Seconds 3
    }
    Assert-Check "Prometheus Scraping API" $promOk $promDetail

    $grafCode = (& curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:3000/api/health")
    Assert-Check "Grafana Health" ($grafCode -eq "200") "HTTP $grafCode"
} else {
    Write-Host "[SKIP] Monitoring containers not running (start with .\run_all.ps1 -Monitoring)" -ForegroundColor Yellow
}

# 7) Backup + SHA256SUMS integrity check
if (-not $SkipBackup) {
    & .\scripts\backup.ps1 | Out-Null
    $latestBak = Get-ChildItem "backups" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    $hasManifest = ($null -ne $latestBak) -and (Test-Path (Join-Path $latestBak.FullName "SHA256SUMS.txt"))
    Assert-Check "Automated Backup & SHA256" $hasManifest ("latest=" + $(if ($latestBak) { $latestBak.Name } else { "none" }))
}

Write-Host ""
if ($failed -gt 0) {
    Write-Host "SMOKE TEST FAILED ($failed check(s) failed)." -ForegroundColor Red
    exit 1
}
Write-Host "ALL LIVE SMOKE TESTS PASSED!" -ForegroundColor Green
