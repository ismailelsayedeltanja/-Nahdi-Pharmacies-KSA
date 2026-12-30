<#
Nahdi RAG - Shift-Left Quality & Security Gate (Python 3.11 / Docker / Monitoring)
#>
param(
    [switch]$Fix,
    [switch]$Strict,
    [switch]$Fast,
    [switch]$SkipDocker,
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
    Write-Host "=== Nahdi RAG Production Pre-Flight Gate (Python 3.11 / Docker) ===" -ForegroundColor Cyan

    # --- [1/6] UTF-8 (no BOM), Python syntax/warnings & PowerShell syntax ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host "[1/6] Checking UTF-8, Python syntax/warnings & PowerShell scripts..." -ForegroundColor Cyan
    $badFiles = New-Object System.Collections.Generic.List[string]
    $utf8Strict = New-Object System.Text.UTF8Encoding($false, $true)

    foreach ($dir in $TargetDirs) {
        $pyFiles = @(Get-ChildItem -Path $dir -Recurse -Filter "*.py" -File -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch "\\__pycache__\\" })
        foreach ($pf in $pyFiles) {
            try {
                $raw = [System.IO.File]::ReadAllBytes($pf.FullName)
                [void]$utf8Strict.GetString($raw)
                if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) {
                    $badFiles.Add("$($pf.FullName) (UTF-8 BOM detected)")
                }
            } catch {
                $badFiles.Add("$($pf.FullName) (Invalid UTF-8)")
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
            $badFiles.Add("$($psf.Name): PS syntax error line $($parseErrs[0].Extent.StartLineNumber)")
        }
    }

    $compileExit = 0
    if (-not (Test-Tool "python")) {
        $badFiles.Add("python not found in PATH (activate .nahdi venv first)")
        $compileExit = 1
    } elseif ($TargetDirs.Count -gt 0) {
        & python -W error::SyntaxWarning -m compileall -q @TargetDirs
        $compileExit = $LASTEXITCODE
    }
    $t.Stop()
    if ($compileExit -ne 0 -or $badFiles.Count -gt 0) {
        foreach ($bf in $badFiles) { Write-Host "  ERROR: $bf" -ForegroundColor Red }
        Add-Result "1. Syntax & UTF-8" "FAIL" $t.Elapsed.TotalSeconds "Syntax, PS, or encoding error"
        $HasFailure = $true
    } else {
        Add-Result "1. Syntax & UTF-8" "PASS" $t.Elapsed.TotalSeconds "Python & PowerShell syntax + UTF-8 clean"
    }

    # --- [2/6] Ruff (py311 fatal bugs, async & SAST) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host "[2/6] Running Ruff (py311 fatal bugs, async & SAST security)..." -ForegroundColor Cyan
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
        $stRuff = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }
        Add-Result "2. Ruff (py311+SAST)" $stRuff $t.Elapsed.TotalSeconds "ruff/uvx not installed"
    } elseif ($ruffExit -ne 0) {
        Add-Result "2. Ruff (py311+SAST)" "FAIL" $t.Elapsed.TotalSeconds "Fatal bugs or security issues found"
        $HasFailure = $true
    } else {
        Add-Result "2. Ruff (py311+SAST)" "PASS" $t.Elapsed.TotalSeconds "Clean against py311 + security rules"
    }

    # --- [3/6] Secret Scan & Git Hygiene (including secrets/, backups/, monitoring/) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host "[3/6] Scanning for leaked secrets & Git hygiene..." -ForegroundColor Cyan
    $secretHits = New-Object System.Collections.Generic.List[string]
    if ((Test-Tool "git") -and (Test-Path ".git")) {
        foreach ($sf in @(".env", ".env.local", ".env.prod", ".env.production")) {
            & git ls-files --error-unmatch $sf 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) {
                $secretHits.Add("CRITICAL: '$sf' is tracked in Git! Run: git rm --cached $sf")
            }
        }
        $trackedSensitive = @(& git ls-files "*.pem" "*.key" "*.p12" "*.pfx" "secrets/*" "backups/*" 2>$null)
        foreach ($ts in $trackedSensitive) {
            if ($ts) { $secretHits.Add("CRITICAL: Sensitive file '$ts' is tracked in Git!") }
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
                $secretHits.Add("LEAK [$($sp.Name)] in ${cfPath}:$($m[0].LineNumber)")
            }
        }
    }
    $t.Stop()
    if ($secretHits.Count -gt 0) {
        foreach ($sh in $secretHits) { Write-Host "  $sh" -ForegroundColor Red }
        Add-Result "3. Secret Scan" "FAIL" $t.Elapsed.TotalSeconds "$($secretHits.Count) secret/git issue(s)"
        $HasFailure = $true
    } else {
        Add-Result "3. Secret Scan" "PASS" $t.Elapsed.TotalSeconds "No hardcoded keys; .env/secrets/backups safe"
    }

    # --- [4/6] Static Type Check (mypy on app/ & scripts/) + Alembic single-head check ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($Fast) {
        $t.Stop()
        Add-Result "4. Type & Alembic" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"
    } else {
        $typeErrs = New-Object System.Collections.Generic.List[string]
        if ((Test-Tool "mypy") -or (Test-PythonModule "mypy")) {
            Write-Host "[4/6] Running mypy (app/ & scripts/) + Alembic head check..." -ForegroundColor Cyan
            $mypyTargets = @(@("app", "scripts") | Where-Object { Test-Path $_ })
            $mypyArgs = $mypyTargets + @("--no-error-summary")
            if ($Strict) { $mypyArgs += @("--warn-unused-ignores", "--check-untyped-defs") }
            if (Test-Tool "mypy") { & mypy @mypyArgs } else { & python -m mypy @mypyArgs }
            if ($LASTEXITCODE -ne 0) { $typeErrs.Add("mypy type errors detected") }
        } elseif ($Strict) {
            $typeErrs.Add("mypy not installed")
        }

        if ((Test-Path "alembic.ini") -and (Test-PythonModule "alembic")) {
            $heads = @(& python -m alembic heads 2>$null | Where-Object { $_ -match "\(head\)" })
            if ($heads.Count -gt 1) {
                $typeErrs.Add("Multiple Alembic heads detected ($($heads.Count)) - merge required")
            }
        }
        $t.Stop()
        if ($typeErrs.Count -gt 0) {
            foreach ($te in $typeErrs) { Write-Host "  ERROR: $te" -ForegroundColor Red }
            Add-Result "4. Type & Alembic" "FAIL" $t.Elapsed.TotalSeconds ($typeErrs -join "; ")
            $HasFailure = $true
        } else {
            Add-Result "4. Type & Alembic" "PASS" $t.Elapsed.TotalSeconds "Zero mypy errors; Alembic head clean"
        }
    }

    # --- [5/6] Docker, Compose Profiles (prod/dev/monitoring), Caddy & Monitoring files ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($SkipDocker -and -not $Strict -and -not $Up) {
        $t.Stop()
        Add-Result "5. Docker & Infra" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-SkipDocker mode)"
    } else {
        Write-Host "[5/6] Validating Docker, Compose profiles, Caddy & monitoring configs..." -ForegroundColor Cyan
        $dockerErrs = New-Object System.Collections.Generic.List[string]
        if (-not (Test-Tool "docker")) {
            $dockerErrs.Add("docker CLI not found in PATH")
        } else {
            & docker info 2>$null | Out-Null
            if ($LASTEXITCODE -ne 0) {
                $dockerErrs.Add("Docker Engine is not running (start Docker Desktop or pass -SkipDocker)")
            }
            & docker compose config -q
            if ($LASTEXITCODE -ne 0) { $dockerErrs.Add("docker-compose.yml invalid (default profile)") }
            if ($HasDevProfile) {
                & docker compose --profile dev config -q
                if ($LASTEXITCODE -ne 0) { $dockerErrs.Add("docker-compose.yml invalid (dev profile)") }
            }
            if ($HasMonProfile) {
                & docker compose --profile monitoring config -q
                if ($LASTEXITCODE -ne 0) { $dockerErrs.Add("docker-compose.yml invalid (monitoring profile)") }
            }
            $reqFiles = @(
                "docker/Dockerfile.api",
                "docker/Dockerfile.streamlit",
                "docker/Caddyfile",
                ".dockerignore"
            )
            if ($HasMonProfile) {
                $reqFiles += @(
                    "monitoring/prometheus/prometheus.yml",
                    "monitoring/prometheus/alert_rules.yml",
                    "monitoring/alertmanager/alertmanager.yml"
                )
            }
            foreach ($rf in $reqFiles) {
                if (-not (Test-Path $rf)) { $dockerErrs.Add("Missing required infra file: $rf") }
            }
        }
        $t.Stop()
        if ($dockerErrs.Count -gt 0) {
            foreach ($de in $dockerErrs) { Write-Host "  ERROR: $de" -ForegroundColor Red }
            Add-Result "5. Docker & Infra" "FAIL" $t.Elapsed.TotalSeconds "$($dockerErrs.Count) infra config error(s)"
            $HasFailure = $true
        } else {
            Add-Result "5. Docker & Infra" "PASS" $t.Elapsed.TotalSeconds "Compose (all profiles), Caddy & monitoring valid"
        }
    }

    # --- [6/6] Unit Tests (pytest) ---
    $t = [System.Diagnostics.Stopwatch]::StartNew()
    if ($Fast) {
        $t.Stop()
        Add-Result "6. Unit Tests" "SKIP" $t.Elapsed.TotalSeconds "Skipped (-Fast mode)"
    } elseif ((Test-Tool "pytest") -or (Test-PythonModule "pytest")) {
        Write-Host "[6/6] Running unit tests (pytest)..." -ForegroundColor Cyan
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
                Write-Host "  INFO: Install pytest-cov for coverage report." -ForegroundColor Yellow
            }
        }
        if (Test-Tool "pytest") { & pytest @pytestArgs } else { & python -m pytest @pytestArgs }
        $pytestExit = $LASTEXITCODE
        $t.Stop()
        if ($pytestExit -ne 0) {
            Add-Result "6. Unit Tests" "FAIL" $t.Elapsed.TotalSeconds "Unit test failures detected"
            $HasFailure = $true
        } else {
            $detail = if ($covActive) { "All tests passed (with coverage)" } else { "All tests passed" }
            Add-Result "6. Unit Tests" "PASS" $t.Elapsed.TotalSeconds $detail
        }
    } else {
        $t.Stop()
        $stPy = if ($Strict) { $HasFailure = $true; "FAIL" } else { "SKIP" }
        Add-Result "6. Unit Tests" $stPy $t.Elapsed.TotalSeconds "pytest not installed"
    }

    $Stopwatch.Stop()
    Write-Host ""
    $Results | Format-Table -AutoSize | Out-Host
    $totalSec = [math]::Round($Stopwatch.Elapsed.TotalSeconds, 2)

    if ($HasFailure) {
        Write-Host "PRE-FLIGHT FAILED in ${totalSec}s - FIX ERRORS BEFORE BUILDING DOCKER!" -ForegroundColor Red
        exit 1
    }

    Write-Host "ALL QUALITY & SECURITY GATES PASSED in ${totalSec}s - SAFE FOR DOCKER!" -ForegroundColor Green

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
