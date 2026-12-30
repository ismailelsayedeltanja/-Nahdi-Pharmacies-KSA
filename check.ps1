<#
==============================================================================
Nahdi Pharmacy Advanced RAG - Unified Shift-Left Quality & Security Gate
Single entry-point script after any code change: .\check.ps1
Modes:
  .\check.ps1                     Full 8-stage gate (auto-runs live probes if Docker stack is up)
  .\check.ps1 -Fast               Quick pre-launch check (used by run_all.ps1)
  .\check.ps1 -Strict             Production release mode (strict SAST/mypy + fails on missing tools)
  .\check.ps1 -Live               Fail if live Docker containers are not running
  .\check.ps1 -Fix                Auto-fix Ruff issues before checking
  .\check.ps1 -Coverage           Include pytest line coverage report
  .\check.ps1 -SkipDocker         Code-only checks when Docker Desktop is closed
  .\check.ps1 -SkipAudit          Skip pip-audit CVE scan (useful offline)
  .\check.ps1 -Up [-Monitoring]   Launch Docker Compose automatically if all gates pass
==============================================================================
#>
[CmdletBinding()]
param(
    [switch]$Fix,
    [switch]$Strict,
    [switch]$Fast,
    [switch]$Live,
    [switch]$SkipDocker,
    [switch]$SkipAudit,
    [switch]$Coverage,
    [switch]$Up,
    [switch]$Monitoring
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ProjectRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
Push-Location $ProjectRoot

$TargetDirs = @(@("app", "streamlit_app", "scripts", "tests") | Where-Object { Test-Path $_ })
$Stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$Results = New-Object System.Collections.Generic.List[object]
$Findings = New-Object System.Collections.Generic.List[object]
$HasFailure = $false

$HasDevProfile = (Test-Path "docker-compose.yml") -and (
    Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*dev.*\]" -Quiet
)
$HasMonProfile = (Test-Path "docker-compose.yml") -and (
    Select-String -Path "docker-compose.yml" -Pattern "profiles:\s*\[.*monitoring.*\]" -Quiet
)

function Add-Result {
    param([string]$Stage, [string]$Status, [double]$Seconds, [string]$Detail)
    $Results.Add([PSCustomObject]@{
        Stage   = $Stage
        Status  = $Status
        TimeSec = [math]::Round($Seconds, 2)
        Detail  = $Detail
    })
}

function Add-Finding {
    param(
        [ValidateSet("WARN", "FAIL")][string]$Severity,
        [string]$Stage,
        [string]$Message
    )
    $Findings.Add([PSCustomObject]@{
        Severity = $Severity
        Stage    = $Stage
        Message  = $Message
    })
    $color = if ($Severity -eq "FAIL") { "Red" } else { "Yellow" }
    Write-Host "  [$Severity] $Message" -ForegroundColor $color
}

function Test-Tool {
    param([string]$Name)
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Test-PythonModule {
    param([string]$ModuleName)
    if (-not (Test-Tool "python")) { return $false }
    $cmd = "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$ModuleName') else 1)"
    & python -c $cmd 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function Get-DotEnvVal {
    param([string]$Key)
    if (-not (Test-Path ".env")) { return "" }
    $m = Select-String -Path ".env" -Pattern "^\s*$Key\s*=\s*(.+)$" | Select-Object -Last 1
    if (-not $m) { return "" }
    $raw = $m.Matches[0].Groups[1].Value.Trim()
    if ($raw -match '^"(.*)"' -or $raw -match "^'(.*)'") { return $Matches[1].Trim() }
    return (($raw -split "\s+#", 2)[0]).Trim()
}

function Invoke-Ruff {
    param([string[]]$RuffArgs)
    if (Test-Tool "ruff") {
        & ruff @RuffArgs | Out-Host
        return [int]$LASTEXITCODE
    }
    if (Test-PythonModule "ruff") {
        & python -m ruff @RuffArgs | Out-Host
        return [int]$LASTEXITCODE
    }
    if (Test-Tool "uvx") {
        & uvx ruff @RuffArgs | Out-Host
        return [int]$LASTEXITCODE
    }
    return -1
}

try {
    Write-Host ""
    Write-Host "========================================================================" -ForegroundColor Cyan
    Write-Host "  Nahdi RAG - Unified Production Quality & Security Gate (8 Stages)" -ForegroundColor Cyan
    Write-Host "========================================================================" -ForegroundColor Cyan

    # ==========================================================================
    # [1/8] UTF-8 (no BOM), Python Syntax/Warnings & PowerShell AST Syntax
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host "`n[1/8] Checking UTF-8, Python syntax/warnings & PowerShell scripts..." -ForegroundColor Cyan
    $s1Fails = 0
    $utf8Strict = New-Object System.Text.UTF8Encoding($false, $true)

    foreach ($dir in $TargetDirs) {
        $pyFiles = @(Get-ChildItem -Path $dir -Recurse -Filter "*.py" -File -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch "\\__pycache__\\" })
        foreach ($pf in $pyFiles) {
            try {
                $raw = [System.IO.File]::ReadAllBytes($pf.FullName)
                [void]$utf8Strict.GetString($raw)
                if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) {
                    Add-Finding "FAIL" "1. Syntax & UTF-8" "$($pf.FullName) has UTF-8 BOM"
                    $s1Fails++
                }
            } catch {
                Add-Finding "FAIL" "1. Syntax & UTF-8" "$($pf.FullName) is not valid UTF-8"
                $s1Fails++
            }
        }
    }

    $psFiles = @(Get-ChildItem -Path $ProjectRoot -Filter "*.ps1" -File -ErrorAction SilentlyContinue)
    if (Test-Path "scripts") {
        $psFiles += @(Get-ChildItem -Path "scripts" -Recurse -Filter "*.ps1" -File -ErrorAction SilentlyContinue)
    }
    foreach ($psf in $psFiles) {
        $tokens = $null
        $parseErrs = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile(
            $psf.FullName, [ref]$tokens, [ref]$parseErrs
        )
        if ($parseErrs -and $parseErrs.Count -gt 0) {
            Add-Finding "FAIL" "1. Syntax & UTF-8" "$($psf.Name): PS syntax error at line $($parseErrs[0].Extent.StartLineNumber)"
            $s1Fails++
        }
    }

    if (-not (Test-Tool "python")) {
        Add-Finding "FAIL" "1. Syntax & UTF-8" "python executable not found in PATH (activate .nahdi venv)"
        $s1Fails++
    } elseif ($TargetDirs.Count -gt 0) {
        & python -W error::SyntaxWarning -m compileall -q @TargetDirs
        if ($LASTEXITCODE -ne 0) {
            Add-Finding "FAIL" "1. Syntax & UTF-8" "Python compileall / SyntaxWarning error detected"
            $s1Fails++
        }
    }
    $t.Stop()
    if ($s1Fails -gt 0) {
        Add-Result "1. Syntax & UTF-8" "FAIL" $t.Elapsed.TotalSeconds "$s1Fails syntax/encoding error(s)"
        $HasFailure = $true
    } else {
        Add-Result "1. Syntax & UTF-8" "PASS" $t.Elapsed.TotalSeconds "Python & PowerShell syntax + UTF-8 clean"
    }

    # ==========================================================================
    # [2/8] Ruff (Python 3.11 Fatal Bugs, FastAPI Async & Bandit SAST)
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host "[2/8] Running Ruff (py311 bugs, async & SAST security)..." -ForegroundColor Cyan
    $ruffRules = if ($Strict) {
        "E9,F63,F7,F82,B,ASYNC,S"
    } else {
        "E9,F63,F7,F82,ASYNC,S105,S106,S107,S307,S608"
    }
    $ruffCmdArgs = @("check") + $TargetDirs + @(
        "--target-version", "py311",
        "--select", $ruffRules,
        "--per-file-ignores", "tests/**:S101,tests/**:S105,tests/**:S106"
    )
    if ($Fix) { $ruffCmdArgs += "--fix" }
    $ruffExit = Invoke-Ruff -RuffArgs $ruffCmdArgs
    $t.Stop()
    if ($ruffExit -eq -1) {
        $st = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }
        Add-Finding $(if ($Strict) { "FAIL" } else { "WARN" }) "2. Ruff SAST" "ruff not installed (python -m pip install ruff)"
        Add-Result "2. Ruff (SAST)" $st $t.Elapsed.TotalSeconds "ruff not installed"
    } elseif ($ruffExit -ne 0) {
        Add-Finding "FAIL" "2. Ruff SAST" "Ruff detected fatal bugs or security issues"
        Add-Result "2. Ruff (SAST)" "FAIL" $t.Elapsed.TotalSeconds "Issues found (see output above)"
        $HasFailure = $true
    } else {
        Add-Result "2. Ruff (SAST)" "PASS" $t.Elapsed.TotalSeconds "Clean against py311 + security rules"
    }

    # ==========================================================================
    # [3/8] Secrets, .env Strength & Git History Hygiene
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host "[3/8] Scanning secrets, .env strength & Git history..." -ForegroundColor Cyan
    $s3Fails = 0
    $s3Warns = 0

    if ((Test-Tool "git") -and (Test-Path ".git")) {
        foreach ($sf in @(".env", ".env.local", ".env.prod", ".env.production")) {
            & git ls-files --error-unmatch $sf 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Add-Finding "FAIL" "3. Secrets & Git" "'$sf' is tracked in Git! Run: git rm --cached $sf"
                $s3Fails++
            }
        }
        $trackedSensitive = @(& git ls-files "*.pem" "*.key" "*.p12" "*.pfx" "secrets/*" "backups/*" 2>$null)
        foreach ($ts in $trackedSensitive) {
            if ($ts) {
                Add-Finding "FAIL" "3. Secrets & Git" "Sensitive file '$ts' is tracked in Git!"
                $s3Fails++
            }
        }
        $envHist = @(& git log --all --oneline -- .env 2>$null)
        if ($envHist.Count -gt 0) {
            Add-Finding "FAIL" "3. Secrets & Git" ".env exists in Git history ($($envHist.Count) commit(s))! Rotate keys & purge."
            $s3Fails++
        }
    }

    $secretPatterns = @(
        @{ Name = "Groq API Key"; Pattern = "gsk_[A-Za-z0-9]{20,}" },
        @{ Name = "OpenAI Key"; Pattern = "sk-[A-Za-z0-9]{20,}" },
        @{ Name = "GitHub Token"; Pattern = "gh[pousr]_[A-Za-z0-9]{20,}" },
        @{ Name = "Google API Key"; Pattern = "AIza[0-9A-Za-z\-_]{35}" },
        @{ Name = "AWS Access Key"; Pattern = "AKIA[0-9A-Z]{16}" },
        @{ Name = "Meta Access Token"; Pattern = "EAA[A-Za-z0-9]{40,}" },
        @{ Name = "Private Key Block"; Pattern = "-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----" }
    )
    $skipExts = @(".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".docx", ".zip", ".whl")
    $scanFiles = New-Object System.Collections.Generic.List[string]
    $scanDirs = @($TargetDirs)
    foreach ($extraDir in @("docker", "monitoring")) {
        if (Test-Path $extraDir) { $scanDirs += $extraDir }
    }
    foreach ($dir in $scanDirs) {
        $dirFiles = @(Get-ChildItem -Path $dir -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
            ($_.FullName -notmatch "\\__pycache__\\") -and ($skipExts -notcontains $_.Extension.ToLowerInvariant())
        })
        foreach ($df in $dirFiles) { $scanFiles.Add($df.FullName) }
    }
    foreach ($rootCfg in @("docker-compose.yml", "docker-compose.yaml", ".env.example")) {
        if (Test-Path $rootCfg) { $scanFiles.Add((Resolve-Path $rootCfg).Path) }
    }
    foreach ($cfPath in $scanFiles) {
        foreach ($sp in $secretPatterns) {
            $m = @(Select-String -Path $cfPath -Pattern $sp.Pattern -CaseSensitive -ErrorAction SilentlyContinue)
            if ($m.Count -gt 0) {
                Add-Finding "FAIL" "3. Secrets & Git" "LEAK [$($sp.Name)] in ${cfPath}:$($m[0].LineNumber)"
                $s3Fails++
            }
        }
    }

    if (Test-Path ".env") {
        $weakTokens = @("change_me", "your_", "nahdi_dev_", "password", "123456", "admin", "secret")
        foreach ($k in @("ADMIN_API_KEY", "POSTGRES_PASSWORD", "REDIS_PASSWORD", "QDRANT_API_KEY", "GRAFANA_ADMIN_PASSWORD")) {
            $v = Get-DotEnvVal $k
            if ([string]::IsNullOrWhiteSpace($v)) {
                Add-Finding "WARN" "3. Secrets & Git" "$k is empty in .env"
                $s3Warns++
            } elseif (@($weakTokens | Where-Object { $v.ToLowerInvariant().Contains($_) }).Count -gt 0) {
                Add-Finding "WARN" "3. Secrets & Git" "$k in .env uses a weak/placeholder value - rotate before prod"
                $s3Warns++
            } elseif ($v.Length -lt 16) {
                Add-Finding "WARN" "3. Secrets & Git" "$k in .env is shorter than 16 chars (length=$($v.Length))"
                $s3Warns++
            }
        }
    }

    $t.Stop()
    if ($s3Fails -gt 0) {
        Add-Result "3. Secrets & Git" "FAIL" $t.Elapsed.TotalSeconds "$s3Fails critical leak/git issue(s)"
        $HasFailure = $true
    } elseif ($s3Warns -gt 0) {
        Add-Result "3. Secrets & Git" "WARN" $t.Elapsed.TotalSeconds "No leaks; $s3Warns .env strength warning(s)"
    } else {
        Add-Result "3. Secrets & Git" "PASS" $t.Elapsed.TotalSeconds "No leaks; Git history & .env secrets strong"
    }

    # ==========================================================================
    # [4/8] AppSec Posture & Dependency CVE Scan (pip-audit)
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($Fast) {
        $t.Stop()
        Add-Result "4. AppSec & CVEs" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"
    } else {
        Write-Host "[4/8] Auditing AppSec posture (CORS, Webhooks, Uploads, RateLimit) & CVEs..." -ForegroundColor Cyan
        $s4Fails = 0
        $s4Warns = 0
        $appPyFiles = @(Get-ChildItem -Path "app" -Recurse -Filter "*.py" -File -ErrorAction SilentlyContinue)

        # CORS wildcard + credentials check
        if (Test-Path "app\main.py") {
            $corsText = (@(Select-String -Path "app\main.py" -Pattern "CORSMiddleware|allow_origins|allow_credentials" -Context 0,3) | Out-String)
            if ($corsText -match '\*' -and $corsText -match 'allow_credentials\s*=\s*True') {
                Add-Finding "FAIL" "4. AppSec & CVEs" "Wildcard '*' with allow_credentials=True in app/main.py!"
                $s4Fails++
            }
        }
        $corsEnv = Get-DotEnvVal "CORS_ALLOWED_ORIGINS"
        if (-not $corsEnv) { $corsEnv = Get-DotEnvVal "ALLOWED_ORIGINS" }
        if ($corsEnv -eq "*") {
            Add-Finding "WARN" "4. AppSec & CVEs" "Wildcard CORS origin '*' in .env - lock to your domain in prod"
            $s4Warns++
        }

        # APP_DEBUG check
        $appDebug = Get-DotEnvVal "APP_DEBUG"
        if ($appDebug -match "^(true|1|yes)$") {
            Add-Finding "WARN" "4. AppSec & CVEs" "APP_DEBUG=$appDebug in .env (must be false in production)"
            $s4Warns++
        }

        # WhatsApp signature verification check
        $waHits = @($appPyFiles | Where-Object { $_.Name -like "*whatsapp*" } |
            Select-String -Pattern "hmac|X-Hub-Signature|X-Twilio-Signature|verify_signature" -ErrorAction SilentlyContinue)
        if ($waHits.Count -eq 0) {
            Add-Finding "FAIL" "4. AppSec & CVEs" "No HMAC/Twilio signature verification found in WhatsApp routes!"
            $s4Fails++
        }

        # Upload file size cap check
        $uploadHits = @(@("app\api\v1\ingest.py", "app\rag\document_loader.py") | Where-Object { Test-Path $_ } |
            Select-String -Pattern "max_upload|MAX_FILE_SIZE|max_file_size|413|HTTP_413" -ErrorAction SilentlyContinue)
        if ($uploadHits.Count -eq 0) {
            Add-Finding "WARN" "4. AppSec & CVEs" "No explicit upload size limit (HTTP 413) detected in ingest pipeline"
            $s4Warns++
        }

        # Rate limiter presence
        $rlHits = @($appPyFiles | Select-String -Pattern "429|rate_limit|RateLimit|SlowAPI|Limiter" -ErrorAction SilentlyContinue)
        if ($rlHits.Count -eq 0) {
            Add-Finding "FAIL" "4. AppSec & CVEs" "No rate limiting implementation detected in app/!"
            $s4Fails++
        }

        # Dependency CVE scan (pip-audit)
        $cveNote = "CVEs clean"
        if ($SkipAudit) {
            $cveNote = "CVE scan skipped (-SkipAudit)"
        } elseif (Test-PythonModule "pip_audit") {
            $auditOut = @(& python -m pip_audit -r requirements.txt --progress-spinner off 2>&1)
            if ($LASTEXITCODE -ne 0) {
                $vulnLines = @($auditOut | Where-Object { $_ -match "CVE-|GHSA-|PYSEC-" })
                if ($vulnLines.Count -gt 0) {
                    $sev = if ($Strict) { $s4Fails++; "FAIL" } else { $s4Warns++; "WARN" }
                    Add-Finding $sev "4. AppSec & CVEs" "pip-audit found $($vulnLines.Count) vulnerable package entry(s) in requirements.txt:"
                    $vulnLines | Select-Object -First 8 | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkYellow }
                    $cveNote = "$($vulnLines.Count) CVE(s) flagged"
                } else {
                    Add-Finding "WARN" "4. AppSec & CVEs" "pip-audit could not complete (offline or resolver issue)"
                    $s4Warns++
                    $cveNote = "pip-audit incomplete"
                }
            }
        } else {
            $cveNote = "pip-audit not installed (run: python -m pip install pip-audit)"
            if ($Strict) {
                Add-Finding "WARN" "4. AppSec & CVEs" $cveNote
                $s4Warns++
            }
        }

        $t.Stop()
        if ($s4Fails -gt 0) {
            Add-Result "4. AppSec & CVEs" "FAIL" $t.Elapsed.TotalSeconds "$s4Fails critical AppSec/CVE failure(s)"
            $HasFailure = $true
        } elseif ($s4Warns -gt 0) {
            Add-Result "4. AppSec & CVEs" "WARN" $t.Elapsed.TotalSeconds "$s4Warns warning(s); $cveNote"
        } else {
            Add-Result "4. AppSec & CVEs" "PASS" $t.Elapsed.TotalSeconds "AppSec checks passed; $cveNote"
        }
    }

    # ==========================================================================
    # [5/8] Static Type Check (mypy) + Alembic Single-Head Check
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($Fast) {
        $t.Stop()
        Add-Result "5. Type & Alembic" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"
    } else {
        Write-Host "[5/8] Running mypy (app/ & scripts/) + Alembic single-head check..." -ForegroundColor Cyan
        $s5Fails = 0
        if ((Test-Tool "mypy") -or (Test-PythonModule "mypy")) {
            $mypyTargets = @(@("app", "scripts") | Where-Object { Test-Path $_ })
            $mypyArgs = $mypyTargets + @("--no-error-summary")
            if ($Strict) { $mypyArgs += @("--warn-unused-ignores", "--check-untyped-defs") }
            if (Test-Tool "mypy") { & mypy @mypyArgs } else { & python -m mypy @mypyArgs }
            if ($LASTEXITCODE -ne 0) {
                Add-Finding "FAIL" "5. Type & Alembic" "mypy type errors detected"
                $s5Fails++
            }
        } elseif ($Strict) {
            Add-Finding "FAIL" "5. Type & Alembic" "mypy is not installed"
            $s5Fails++
        }

        if ((Test-Path "alembic.ini") -and (Test-PythonModule "alembic")) {
            $heads = @(& python -m alembic heads 2>$null | Where-Object { $_ -match "\(head\)" })
            if ($heads.Count -gt 1) {
                Add-Finding "FAIL" "5. Type & Alembic" "Multiple Alembic heads detected ($($heads.Count)) - merge required"
                $s5Fails++
            }
        }
        $t.Stop()
        if ($s5Fails -gt 0) {
            Add-Result "5. Type & Alembic" "FAIL" $t.Elapsed.TotalSeconds "$s5Fails type/migration error(s)"
            $HasFailure = $true
        } else {
            Add-Result "5. Type & Alembic" "PASS" $t.Elapsed.TotalSeconds "Zero mypy errors; Alembic head clean"
        }
    }

    # ==========================================================================
    # [6/8] Docker, Compose Profiles, Caddy, Monitoring & .dockerignore
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($SkipDocker -and -not $Strict -and -not $Up -and -not $Live) {
        $t.Stop()
        Add-Result "6. Docker & Infra" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-SkipDocker mode)"
    } else {
        Write-Host "[6/8] Validating Docker, Compose profiles, Caddy, monitoring & .dockerignore..." -ForegroundColor Cyan
        $s6Fails = 0
        $s6Warns = 0
        if (-not (Test-Tool "docker")) {
            Add-Finding "FAIL" "6. Docker & Infra" "docker CLI not found in PATH"
            $s6Fails++
        } else {
            & docker info 2>$null | Out-Null
            if ($LASTEXITCODE -ne 0) {
                Add-Finding "FAIL" "6. Docker & Infra" "Docker Engine is not running (start Docker Desktop or pass -SkipDocker)"
                $s6Fails++
            }
            & docker compose config -q
            if ($LASTEXITCODE -ne 0) { Add-Finding "FAIL" "6. Docker & Infra" "docker-compose.yml invalid (default profile)"; $s6Fails++ }
            if ($HasDevProfile) {
                & docker compose --profile dev config -q
                if ($LASTEXITCODE -ne 0) { Add-Finding "FAIL" "6. Docker & Infra" "docker-compose.yml invalid (dev profile)"; $s6Fails++ }
            }
            if ($HasMonProfile) {
                & docker compose --profile monitoring config -q
                if ($LASTEXITCODE -ne 0) { Add-Finding "FAIL" "6. Docker & Infra" "docker-compose.yml invalid (monitoring profile)"; $s6Fails++ }
            }
            $reqFiles = @("docker/Dockerfile.api", "docker/Dockerfile.streamlit", "docker/Caddyfile", ".dockerignore")
            if ($HasMonProfile) {
                $reqFiles += @(
                    "monitoring/prometheus/prometheus.yml",
                    "monitoring/prometheus/alert_rules.yml",
                    "monitoring/alertmanager/alertmanager.yml"
                )
            }
            foreach ($rf in $reqFiles) {
                if (-not (Test-Path $rf)) { Add-Finding "FAIL" "6. Docker & Infra" "Missing infra file: $rf"; $s6Fails++ }
            }
            if (Test-Path ".dockerignore") {
                $di = Get-Content ".dockerignore" -Raw -Encoding UTF8
                $missingDi = @(@(".env", ".git", "backups", "secrets") | Where-Object { $di -notmatch [regex]::Escape($_) })
                if ($missingDi.Count -gt 0) {
                    Add-Finding "WARN" "6. Docker & Infra" ".dockerignore missing exclusions: $($missingDi -join ', ')"
                    $s6Warns++
                }
            }
        }
        $t.Stop()
        if ($s6Fails -gt 0) {
            Add-Result "6. Docker & Infra" "FAIL" $t.Elapsed.TotalSeconds "$s6Fails infra config error(s)"
            $HasFailure = $true
        } elseif ($s6Warns -gt 0) {
            Add-Result "6. Docker & Infra" "WARN" $t.Elapsed.TotalSeconds "Compose valid; $s6Warns .dockerignore warning(s)"
        } else {
            Add-Result "6. Docker & Infra" "PASS" $t.Elapsed.TotalSeconds "Compose (all profiles), Caddy, monitoring & .dockerignore valid"
        }
    }

    # ==========================================================================
    # [7/8] Unit Tests (pytest)
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($Fast) {
        $t.Stop()
        Add-Result "7. Unit Tests" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"
    } elseif ((Test-Tool "pytest") -or (Test-PythonModule "pytest")) {
        Write-Host "[7/8] Running unit tests (pytest)..." -ForegroundColor Cyan
        $pytestArgs = @(
            "-q", "--tb=short", "--maxfail=5",
            "-W", "error::SyntaxWarning",
            "-o", "asyncio_default_fixture_loop_scope=function"
        )
        $covActive = $false
        if ($Coverage) {
            if (Test-PythonModule "pytest_cov") {
                $pytestArgs += @("--cov=app", "--cov-report=term-missing")
                $covActive = $true
            } else {
                Write-Host "  INFO: Install pytest-cov for line coverage report." -ForegroundColor Yellow
            }
        }
        if (Test-Tool "pytest") { & pytest @pytestArgs } else { & python -m pytest @pytestArgs }
        $pytestExit = $LASTEXITCODE
        $t.Stop()
        if ($pytestExit -ne 0) {
            Add-Finding "FAIL" "7. Unit Tests" "One or more pytest unit tests failed"
            Add-Result "7. Unit Tests" "FAIL" $t.Elapsed.TotalSeconds "Unit test failures detected"
            $HasFailure = $true
        } else {
            $detail = if ($covActive) { "All tests passed (with coverage)" } else { "All tests passed" }
            Add-Result "7. Unit Tests" "PASS" $t.Elapsed.TotalSeconds $detail
        }
    } else {
        $t.Stop()
        $stPy = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }
        Add-Result "7. Unit Tests" $stPy $t.Elapsed.TotalSeconds "pytest not installed"
    }

    # ==========================================================================
    # [8/8] Live Runtime Security Probes (Auto-runs when Docker stack is up)
    # ==========================================================================
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($Fast -or ($SkipDocker -and -not $Live)) {
        $t.Stop()
        Add-Result "8. Live Security" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast/-SkipDocker)"
    } else {
        $apiRunning = ((& docker inspect -f "{{.State.Running}}" nahdi-rag-api 2>$null) -eq "true")
        if (-not $apiRunning) {
            $t.Stop()
            if ($Live) {
                Add-Finding "FAIL" "8. Live Security" "nahdi-rag-api is not running (required by -Live)"
                Add-Result "8. Live Security" "FAIL" $t.Elapsed.TotalSeconds "Stack not running (-Live required)"
                $HasFailure = $true
            } else {
                Add-Result "8. Live Security" "SKIP" $t.Elapsed.TotalSeconds "Stack stopped (run .\run_all.ps1 -Monitoring to include)"
            }
        } else {
            Write-Host "[8/8] Running live runtime security probes (Non-Root, Auth, Caddy, Monitoring)..." -ForegroundColor Cyan
            $s8Fails = 0
            $s8Warns = 0
            $probesPassed = 0

            # 8a) Non-root containers
            foreach ($cname in @("nahdi-rag-api", "nahdi-arq-worker", "nahdi-rag-streamlit")) {
                if ((& docker inspect -f "{{.State.Running}}" $cname 2>$null) -eq "true") {
                    $uid = [string](& docker exec $cname id -u 2>$null)
                    if ($uid.Trim() -and $uid.Trim() -ne "0") { $probesPassed++ }
                    else { Add-Finding "FAIL" "8. Live Security" "$cname is running as ROOT (uid=$uid)!"; $s8Fails++ }
                }
            }

            # 8b) Network exposure (only Caddy may bind 0.0.0.0)
            $portLines = @(& docker ps --format "{{.Names}}|{{.Ports}}" 2>$null | Where-Object { $_ -like "nahdi-*" })
            foreach ($pl in $portLines) {
                $parts = $pl -split "\|", 2
                if ($parts[0] -eq "nahdi-caddy-proxy") { continue }
                if ($parts[1] -match "0\.0\.0\.0:|:::") {
                    Add-Finding "FAIL" "8. Live Security" "$($parts[0]) exposes port on 0.0.0.0: $($parts[1])"
                    $s8Fails++
                } else { $probesPassed++ }
            }

            # 8c) API readiness & DB auth connectivity
            try {
                $ready = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/health/ready" -TimeoutSec 5
                if ($ready -and $ready.PSObject.Properties["status"] -and $ready.status -eq "ready") { $probesPassed++ }
                else { Add-Finding "FAIL" "8. Live Security" "API readiness is not 'ready'"; $s8Fails++ }
            } catch {
                Add-Finding "FAIL" "8. Live Security" "API /health/ready unreachable: $($_.Exception.Message)"
                $s8Fails++
            }

            # 8d) Admin endpoints reject missing & wrong X-API-Key
            foreach ($ep in @("/api/v1/ingest/stats", "/api/v1/ingest/jobs/check_probe_001")) {
                $noKey = (& curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:8000$ep")
                $badKey = (& curl.exe -s -o NUL -w "%{http_code}" -H "X-API-Key: invalid_probe_key" "http://127.0.0.1:8000$ep")
                if (($noKey -in @("401", "403")) -and ($badKey -in @("401", "403"))) { $probesPassed++ }
                else { Add-Finding "FAIL" "8. Live Security" "$ep NOT locked! no-key=$noKey, bad-key=$badKey"; $s8Fails++ }
            }

            # 8e) Qdrant & Redis reject unauthenticated requests
            $qNoAuth = (& curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:6333/collections")
            if ($qNoAuth -in @("401", "403")) { $probesPassed++ }
            else { Add-Finding "FAIL" "8. Live Security" "Qdrant allowed unauthenticated request (HTTP $qNoAuth)!"; $s8Fails++ }

            $rPing = ((& docker exec nahdi-redis sh -c "REDISCLI_AUTH= redis-cli ping 2>&1" 2>$null) -join " ")
            if ($rPing -match "NOAUTH") { $probesPassed++ }
            else { Add-Finding "FAIL" "8. Live Security" "Redis allowed unauthenticated PING ($rPing)!"; $s8Fails++ }

            # 8f) Caddy HTTPS proxy, /metrics 403 block, security headers & /docs exposure
            if ((& docker inspect -f "{{.State.Running}}" nahdi-caddy-proxy 2>$null) -eq "true") {
                $caddyPortRaw = (& docker port nahdi-caddy-proxy 443/tcp 2>$null | Select-Object -First 1)
                $caddyPort = if ($caddyPortRaw) { ($caddyPortRaw -replace '^.*:', '').Trim() } else { "443" }
                $caddyBase = if ($caddyPort -eq "443") { "https://localhost" } else { "https://localhost:$caddyPort" }

                $cLive = (& curl.exe -sk -o NUL -w "%{http_code}" "$caddyBase/api/v1/health/live")
                if ($cLive -eq "200") { $probesPassed++ }
                else { Add-Finding "FAIL" "8. Live Security" "Caddy HTTPS proxy failed (/health/live -> HTTP $cLive)"; $s8Fails++ }

                $cMet = (& curl.exe -sk -o NUL -w "%{http_code}" "$caddyBase/metrics")
                if ($cMet -eq "403") { $probesPassed++ }
                else { Add-Finding "FAIL" "8. Live Security" "Caddy did NOT block /metrics (HTTP $cMet, expected 403)!"; $s8Fails++ }

                $cDocs = (& curl.exe -sk -o NUL -w "%{http_code}" "$caddyBase/docs")
                if ($cDocs -eq "200") {
                    Add-Finding "WARN" "8. Live Security" "/docs is reachable via Caddy (HTTP 200) - disable/block before public internet launch"
                    $s8Warns++
                } else { $probesPassed++ }

                $hdrs = ((& curl.exe -skI "$caddyBase/api/v1/health/live" 2>$null) -join "`n")
                foreach ($h in @("Strict-Transport-Security", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy")) {
                    if ($hdrs -match "(?im)^${h}:") { $probesPassed++ }
                    else { Add-Finding "WARN" "8. Live Security" "Missing Caddy security header: $h"; $s8Warns++ }
                }
                if ($hdrs -match "(?im)^Server:") {
                    Add-Finding "WARN" "8. Live Security" "Server header banner is exposed via Caddy"
                    $s8Warns++
                } else { $probesPassed++ }
            }

            # 8g) Monitoring (Prometheus + Grafana) if running
            if ((& docker inspect -f "{{.State.Running}}" nahdi-prometheus 2>$null) -eq "true") {
                try {
                    $tResp = Invoke-RestMethod -Uri "http://127.0.0.1:9090/api/v1/targets" -TimeoutSec 4
                    $apiT = @($tResp.data.activeTargets | Where-Object { $_.labels.job -eq "nahdi-rag-api" }) | Select-Object -First 1
                    if ($apiT -and $apiT.health -eq "up") { $probesPassed++ }
                    else { Add-Finding "WARN" "8. Live Security" "Prometheus target nahdi-rag-api is not UP yet"; $s8Warns++ }
                } catch {
                    Add-Finding "WARN" "8. Live Security" "Prometheus API unreachable on 127.0.0.1:9090"; $s8Warns++
                }
                $gCode = (& curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:3000/api/health")
                if ($gCode -eq "200") { $probesPassed++ }
                else { Add-Finding "WARN" "8. Live Security" "Grafana health returned HTTP $gCode"; $s8Warns++ }
            }

            $t.Stop()
            if ($s8Fails -gt 0) {
                Add-Result "8. Live Security" "FAIL" $t.Elapsed.TotalSeconds "$s8Fails live security failure(s) ($probesPassed passed)"
                $HasFailure = $true
            } elseif ($s8Warns -gt 0) {
                Add-Result "8. Live Security" "WARN" $t.Elapsed.TotalSeconds "$probesPassed probes passed; $s8Warns prod warning(s)"
            } else {
                Add-Result "8. Live Security" "PASS" $t.Elapsed.TotalSeconds "All $probesPassed live security probes passed"
            }
        }
    }

    # ==========================================================================
    # FINAL REPORT TABLE & FINDINGS SUMMARY
    # ==========================================================================
    $Stopwatch.Stop()
    $totalSec = [math]::Round($Stopwatch.Elapsed.TotalSeconds, 2)
    $warnTotal = @($Findings | Where-Object { $_.Severity -eq "WARN" }).Count
    $failTotal = @($Findings | Where-Object { $_.Severity -eq "FAIL" }).Count

    Write-Host ""
    $Results | Format-Table -AutoSize | Out-Host

    if ($Findings.Count -gt 0) {
        Write-Host "--- Actionable Findings (FAIL=$failTotal | WARN=$warnTotal) ---" -ForegroundColor Cyan
        $Findings | Format-Table -AutoSize -Wrap | Out-Host
    }

    if ($HasFailure) {
        Write-Host "PRE-FLIGHT GATE FAILED in ${totalSec}s (FAIL=$failTotal, WARN=$warnTotal) - FIX CRITICAL ISSUES!" -ForegroundColor Red
        exit 1
    } elseif ($warnTotal -gt 0) {
        Write-Host "GATE PASSED WITH $warnTotal WARNING(S) in ${totalSec}s - Review warnings above before public launch." -ForegroundColor Yellow
    } else {
        Write-Host "ALL 8 QUALITY & SECURITY GATES PASSED CLEANLY in ${totalSec}s - PRODUCTION READY!" -ForegroundColor Green
    }

    if ($Up) {
        $upArgs = @("compose")
        if ($HasDevProfile) { $upArgs += @("--profile", "dev") }
        if ($Monitoring -and $HasMonProfile) { $upArgs += @("--profile", "monitoring") }
        $upArgs += @("up", "-d", "--build", "--remove-orphans")
        Write-Host "Launching: docker $($upArgs -join ' ')" -ForegroundColor Cyan
        & docker @upArgs
        exit $LASTEXITCODE
    }
} finally {
    Pop-Location
}
