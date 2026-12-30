<# Nahdi Advanced RAG - Production Zero-Touch Orchestrator (PowerShell 5.1 & 7+) #>
param(
    [switch]$Prod,
    [switch]$Monitoring,
    [switch]$ForceRebuild,
    [switch]$SkipChecks,
    [switch]$NoSeed,
    [int]$ReadyTimeoutSec = 120
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:DOCKER_BUILDKIT = "1"
$env:COMPOSE_DOCKER_CLI_BUILD = "1"

$ProjectRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$TotalWatch = [System.Diagnostics.Stopwatch]::StartNew()
$StateFile = ".run_state.json"

Push-Location $ProjectRoot
try {
    $HasDevProfile = (Test-Path "docker-compose.yml") -and (
        Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*dev.*\]" -Quiet
    )
    $HasMonProfile = (Test-Path "docker-compose.yml") -and (
        Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*monitoring.*\]" -Quiet
    )

    function Invoke-DockerCompose {
        param(
            [string[]]$ComposeArgs,
            [switch]$WithDevProfile,
            [switch]$WithMonitoring,
            [switch]$AllowFailure
        )
        $fullArgs = @("compose")
        if ($WithDevProfile -and $HasDevProfile) { $fullArgs += @("--profile", "dev") }
        if ($WithMonitoring -and $HasMonProfile) { $fullArgs += @("--profile", "monitoring") }
        $fullArgs += $ComposeArgs
        & docker @fullArgs
        $code = $LASTEXITCODE
        if (($code -ne 0) -and (-not $AllowFailure)) {
            throw "docker $($fullArgs -join ' ') failed with exit code $code."
        }
        return $code
    }

    function Test-DockerReady {
        & docker info 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    }

    function Get-ContainerState {
        param(
            [string]$ServiceName,
            [switch]$WithDevProfile,
            [switch]$WithMonitoring
        )
        $psArgs = @("compose")
        if ($WithDevProfile -and $HasDevProfile) { $psArgs += @("--profile", "dev") }
        if ($WithMonitoring -and $HasMonProfile) { $psArgs += @("--profile", "monitoring") }
        $psArgs += @("ps", "-a", "-q", $ServiceName)
        $cid = (& docker @psArgs 2>$null | Select-Object -First 1)
        if ([string]::IsNullOrWhiteSpace($cid)) { return "missing" }
        $st = (& docker inspect -f "{{.State.Status}}" $cid 2>$null | Select-Object -First 1)
        if ([string]::IsNullOrWhiteSpace($st)) { return "missing" }
        return $st.Trim().ToLower()
    }

    function Get-EnvValue {
        param([string]$Key)
        if (-not (Test-Path ".env")) { return "" }
        $line = Get-Content ".env" | Where-Object { $_ -match "^\s*$Key\s*=" } | Select-Object -First 1
        if (-not $line) { return "" }
        $rawVal = ($line -split "=", 2)[1].Trim()
        if ($rawVal -match '^"(.*)"' -or $rawVal -match "^'(.*)'") { return $Matches[1].Trim() }
        return (($rawVal -split "\s+#", 2)[0]).Trim()
    }

    function Get-FolderHash {
        param([string[]]$Paths)
        $entries = New-Object System.Collections.Generic.List[string]
        foreach ($p in $Paths) {
            if (Test-Path $p -PathType Leaf) {
                $fh = (Get-FileHash -Path $p -Algorithm SHA256).Hash
                $entries.Add("${p}:${fh}")
            } elseif (Test-Path $p -PathType Container) {
                $files = @(Get-ChildItem -Path $p -Recurse -File |
                    Where-Object { $_.FullName -notmatch "\\(__pycache__|\.pytest_cache)\\|\.pyc$" } |
                    Sort-Object FullName)
                foreach ($f in $files) {
                    $rel = $f.FullName.Substring($ProjectRoot.Length).TrimStart("\")
                    $fh = (Get-FileHash -Path $f.FullName -Algorithm SHA256).Hash
                    $entries.Add("${rel}:${fh}")
                }
            }
        }
        $bytes = [System.Text.Encoding]::UTF8.GetBytes(($entries -join "|"))
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            return ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace "-", "")
        } finally {
            $sha.Dispose()
        }
    }

    # --- [0/9] Pre-flight .env & check.ps1 ---
    Write-Host "`n[0/9] Checking .env configuration & pre-flight quality gate..." -ForegroundColor Cyan
    if (-not (Test-Path ".env")) {
        if (Test-Path ".env.example") {
            Copy-Item ".env.example" ".env"
            Write-Host "  - Created .env from .env.example. Add your GROQ_API_KEY in .env." -ForegroundColor Yellow
        } else {
            throw "Neither .env nor .env.example was found in $ProjectRoot."
        }
    }

    $groqKey = Get-EnvValue "GROQ_API_KEY"
    if ([string]::IsNullOrWhiteSpace($groqKey) -or $groqKey -like "*your_groq*") {
        Write-Host "  - WARNING: GROQ_API_KEY is empty or placeholder in .env." -ForegroundColor Yellow
    }
    $pgPass = Get-EnvValue "POSTGRES_PASSWORD"
    if ([string]::IsNullOrWhiteSpace($pgPass)) {
        throw "POSTGRES_PASSWORD cannot be empty in .env."
    }

    if ((-not $SkipChecks) -and (Test-Path ".\check.ps1")) {
        Write-Host "  - Running pre-flight check (check.ps1 -Fast)..." -ForegroundColor Cyan
        & .\check.ps1 -Fast
        if ($LASTEXITCODE -ne 0) { throw "Pre-flight check failed. Fix errors above first." }
    }

    # --- [1/9] Docker Engine ---
    Write-Host "`n[1/9] Checking Docker Desktop..." -ForegroundColor Cyan
    if (-not (Test-DockerReady)) {
        $dockerExe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
        if (Test-Path $dockerExe) {
            Write-Host "  - Starting Docker Desktop..." -ForegroundColor Yellow
            Start-Process $dockerExe
            $attempts = 0
            while ((-not (Test-DockerReady)) -and ($attempts -lt 60)) {
                Start-Sleep -Seconds 2
                $attempts++
                Write-Host "." -NoNewline
            }
            Write-Host ""
        }
        if (-not (Test-DockerReady)) { throw "Docker Desktop did not start in time." }
    }
    Write-Host "  - Docker engine is running (BuildKit enabled)." -ForegroundColor Green

    # --- [2/9] Core Databases (idempotent: Compose auto-recreates if auth/env changed) ---
    Write-Host "`n[2/9] Ensuring core databases (Qdrant, PostgreSQL, Redis)..." -ForegroundColor Cyan
    [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "qdrant", "postgres", "redis"))

    # --- [3/9] Smart Build for API + ARQ Worker ---
    $prevState = @{ api = ""; streamlit = ""; env = "" }
    if (Test-Path $StateFile) {
        try {
            $loaded = Get-Content $StateFile -Raw | ConvertFrom-Json
            if ($loaded.PSObject.Properties["api"]) { $prevState.api = [string]$loaded.api }
            if ($loaded.PSObject.Properties["streamlit"]) { $prevState.streamlit = [string]$loaded.streamlit }
            if ($loaded.PSObject.Properties["env"]) { $prevState.env = [string]$loaded.env }
        } catch {
            Write-Host "  - State file reset cleanly." -ForegroundColor DarkGray
        }
    }

    $curApiHash = Get-FolderHash -Paths @(
        "app", "requirements.txt", "docker/Dockerfile.api", "alembic.ini", "pyproject.toml"
    )
    $curUiHash = Get-FolderHash -Paths @("streamlit_app", "docker/Dockerfile.streamlit")
    $curEnvHash = Get-FolderHash -Paths @(".env", "docker-compose.yml", "docker/Caddyfile")

    Write-Host "`n[3/9] Ensuring API & ARQ Worker services..." -ForegroundColor Cyan
    $apiState = Get-ContainerState -ServiceName "api"
    $workerState = Get-ContainerState -ServiceName "worker"
    $apiUpdated = $false

    if ($ForceRebuild -or ($apiState -ne "running") -or ($workerState -ne "running") -or ($curApiHash -ne $prevState.api)) {
        Write-Host "  - API/Worker changed, stopped, or forced -> building & starting..." -ForegroundColor Yellow
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--build", "api", "worker"))
        $apiUpdated = $true
    } elseif ($curEnvHash -ne $prevState.env) {
        Write-Host "  - Config changed -> recreating api & worker..." -ForegroundColor Yellow
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--force-recreate", "api", "worker"))
        $apiUpdated = $true
    } else {
        Write-Host "  - api & worker : unchanged & running (skipped)" -ForegroundColor DarkGray
    }

    if ($apiUpdated) {
        $fixPerms = "mkdir -p /home/nahdi/.cache/fastembed /home/nahdi/.cache/huggingface " +
            "&& chown -R nahdi:nahdi /home/nahdi/.cache && chmod -R 775 /home/nahdi/.cache"
        [void](Invoke-DockerCompose -ComposeArgs @("exec", "-u", "root", "api", "sh", "-c", $fixPerms) -AllowFailure)
    }

    # --- [4/9] Smart Build for Streamlit ---
    Write-Host "`n[4/9] Ensuring Streamlit UI service..." -ForegroundColor Cyan
    $uiState = Get-ContainerState -ServiceName "streamlit"
    if ($ForceRebuild -or ($uiState -ne "running") -or ($curUiHash -ne $prevState.streamlit)) {
        Write-Host "  - Streamlit changed, stopped, or forced -> building & starting..." -ForegroundColor Yellow
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--build", "streamlit"))
    } elseif ($curEnvHash -ne $prevState.env) {
        Write-Host "  - Config changed -> recreating streamlit..." -ForegroundColor Yellow
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "--force-recreate", "streamlit"))
    } else {
        Write-Host "  - streamlit : unchanged & running (skipped)" -ForegroundColor DarkGray
    }

    # --- [5/9] API & DB Readiness (Fail-Fast) ---
    Write-Host "`n[5/9] Verifying API & DB readiness (timeout: ${ReadyTimeoutSec}s)..." -ForegroundColor Cyan
    $ready = $false
    $maxPolls = [math]::Max(1, [int]($ReadyTimeoutSec / 2))
    for ($i = 1; $i -le $maxPolls; $i++) {
        $liveApiState = Get-ContainerState -ServiceName "api"
        if (($liveApiState -eq "exited") -or ($liveApiState -eq "dead")) {
            Write-Host "  - ERROR: API container crashed (state=$liveApiState). Last 35 log lines:" -ForegroundColor Red
            [void](Invoke-DockerCompose -ComposeArgs @("logs", "--tail=35", "api") -AllowFailure)
            throw "API container exited unexpectedly."
        }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/health/ready" -TimeoutSec 3
            if ($health.status -eq "ready") {
                $ready = $true
                $deps = $health.dependencies
                Write-Host "  - Health: READY (Qdrant=$($deps.qdrant), Postgres=$($deps.postgres), Redis=$($deps.redis))" -ForegroundColor Green
                break
            }
        } catch {}
        if (($i % 5) -eq 0) {
            Write-Host "  - Warming up models/services ($($i * 2)s / ${ReadyTimeoutSec}s)..." -ForegroundColor DarkGray
        }
        Start-Sleep -Seconds 2
    }

    if (-not $ready) {
        Write-Host "  - ERROR: API failed readiness check after ${ReadyTimeoutSec}s. Last 35 log lines:" -ForegroundColor Red
        [void](Invoke-DockerCompose -ComposeArgs @("logs", "--tail=35", "api") -AllowFailure)
        throw "API readiness timeout."
    }

    @{
        api        = $curApiHash
        streamlit  = $curUiHash
        env        = $curEnvHash
        updated_at = (Get-Date -Format "o")
    } | ConvertTo-Json | Set-Content -Path $StateFile -Encoding UTF8

    # --- [6/9] Caddy Reverse Proxy (HTTPS) + Optional Monitoring Stack ---
    Write-Host "`n[6/9] Ensuring Caddy HTTPS Reverse Proxy..." -ForegroundColor Cyan
    $caddyHttpsPort = if ($env:CADDY_HTTPS_PORT) { $env:CADDY_HTTPS_PORT } else { Get-EnvValue "CADDY_HTTPS_PORT" }
    if ([string]::IsNullOrWhiteSpace($caddyHttpsPort)) { $caddyHttpsPort = "443" }

    $caddyState = Get-ContainerState -ServiceName "caddy"
    if ($caddyState -ne "running") {
        $p80 = Get-NetTCPConnection -LocalPort 80 -State Listen -ErrorAction SilentlyContinue
        $p443 = Get-NetTCPConnection -LocalPort 443 -State Listen -ErrorAction SilentlyContinue
        if ($p80 -or $p443) {
            Write-Host "  - Port 80/443 busy on Windows -> binding Caddy to 8080/8443." -ForegroundColor Yellow
            $env:CADDY_HTTP_PORT = "8080"
            $env:CADDY_HTTPS_PORT = "8443"
            $caddyHttpsPort = "8443"
        }
    }
    [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "caddy"))

    if ($Monitoring -and $HasMonProfile) {
        Write-Host "  - Starting Prometheus, Alertmanager & Grafana (--profile monitoring)..." -ForegroundColor Cyan
        [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "prometheus", "alertmanager", "grafana") -WithMonitoring)
    }

    # --- [7/9] PostgreSQL Alembic Migrations ---
    Write-Host "`n[7/9] Applying PostgreSQL Alembic migrations..." -ForegroundColor Cyan
    $migDir = "app/db/migrations/versions"
    if ((Test-Path $migDir) -and (@(Get-ChildItem -Path $migDir -Filter "*.py" -File).Count -gt 0)) {
        [void](Invoke-DockerCompose -ComposeArgs @("exec", "-T", "api", "alembic", "upgrade", "head"))
        Write-Host "  - Alembic migrations up to date." -ForegroundColor Green
    } else {
        Write-Host "  - No migration scripts found (skipped)." -ForegroundColor DarkGray
    }

    # --- [8/9] Auto-seed Qdrant Knowledge Base if empty ---
    Write-Host "`n[8/9] Checking Qdrant Knowledge Base..." -ForegroundColor Cyan
    if ($NoSeed) {
        Write-Host "  - Auto-seeding skipped (-NoSeed)." -ForegroundColor DarkGray
    } else {
        try {
            $adminKey = Get-EnvValue "ADMIN_API_KEY"
            $statsHeaders = if (-not [string]::IsNullOrWhiteSpace($adminKey)) {
                @{ "X-API-Key" = $adminKey }
            } else { @{} }
            $stats = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/ingest/stats" -Headers $statsHeaders -TimeoutSec 5
            if ([int]$stats.points_count -eq 0) {
                if (Test-Path "scripts/ingest_nahdi_kb.py") {
                    Write-Host "  - Qdrant empty -> running scripts.ingest_nahdi_kb..." -ForegroundColor Yellow
                    [void](Invoke-DockerCompose -ComposeArgs @("exec", "-T", "api", "python", "-m", "scripts.ingest_nahdi_kb"))
                }
                $statsAfter = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/ingest/stats" -Headers $statsHeaders -TimeoutSec 5
                Write-Host "  - Seeded Qdrant vectors: $($statsAfter.points_count)" -ForegroundColor Green
            } else {
                Write-Host "  - Qdrant vectors ready: $($stats.points_count)" -ForegroundColor Green
            }
        } catch {
            Write-Host "  - Could not inspect/seed Qdrant stats: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }

    # --- [9/9] Optional Dev ngrok Tunnel ---
    Write-Host "`n[9/9] Checking WhatsApp ngrok tunnel..." -ForegroundColor Cyan
    $ngrokToken = Get-EnvValue "NGROK_AUTHTOKEN"
    $hasNgrok = Select-String -Path "docker-compose.yml" -Pattern "^\s*ngrok:" -Quiet
    $publicUrl = ""

    if ($Prod) {
        Write-Host "  - Production mode (-Prod): ngrok disabled." -ForegroundColor DarkGray
    } elseif ($hasNgrok -and (-not [string]::IsNullOrWhiteSpace($ngrokToken))) {
        if ((Get-ContainerState -ServiceName "ngrok" -WithDevProfile) -ne "running") {
            Write-Host "  - Starting ngrok container (dev profile)..." -ForegroundColor Yellow
            [void](Invoke-DockerCompose -ComposeArgs @("up", "-d", "ngrok") -WithDevProfile)
        }
        for ($n = 1; $n -le 6; $n++) {
            try {
                $tunnels = Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 2
                $httpsTunnel = ($tunnels.tunnels | Where-Object { $_.proto -eq "https" } | Select-Object -First 1)
                if ($httpsTunnel) { $publicUrl = [string]$httpsTunnel.public_url; break }
            } catch {}
            Start-Sleep -Seconds 1
        }
    } else {
        Write-Host "  - ngrok not configured (skipped)." -ForegroundColor DarkGray
    }

    # --- Summary ---
    $TotalWatch.Stop()
    $elapsedSec = [math]::Round($TotalWatch.Elapsed.TotalSeconds, 1)
    $caddyUrl = if ($caddyHttpsPort -eq "443") { "https://localhost" } else { "https://localhost:$caddyHttpsPort" }
    Write-Host "`n=== Nahdi Advanced RAG Ready in ${elapsedSec}s ===" -ForegroundColor Green
    Write-Host "  Caddy HTTPS Proxy : $caddyUrl"
    Write-Host "  Streamlit Console : http://127.0.0.1:8501"
    Write-Host "  Swagger API Docs  : http://127.0.0.1:8000/docs"
    Write-Host "  Health Check      : http://127.0.0.1:8000/api/v1/health/ready"
    Write-Host "  Qdrant Dashboard  : http://127.0.0.1:6333/dashboard"
    if ($Monitoring) {
        Write-Host "  Grafana Dashboard : http://127.0.0.1:3000" -ForegroundColor Cyan
        Write-Host "  Prometheus Alerts : http://127.0.0.1:9090/alerts" -ForegroundColor Cyan
        Write-Host "  Alertmanager      : http://127.0.0.1:9093" -ForegroundColor Cyan
    }
    if ($publicUrl) { Write-Host "  WhatsApp Webhook  : $publicUrl/api/v1/whatsapp/webhook" -ForegroundColor Green }
    Write-Host ""
} catch {
    Write-Host "`nLAUNCH FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    Pop-Location
}
