<#
.SYNOPSIS
    Automated production backup for PostgreSQL 16 (pg_dump -Fc) and Qdrant (Snapshots API).
.EXAMPLE
    .\scripts\backup.ps1
    .\scripts\backup.ps1 -KeepLast 14
#>
[CmdletBinding()]
param(
    [int]$KeepLast = 7,
    [string]$BackupRoot = "backups"
)

$ErrorActionPreference = "Stop"

function Get-DotEnvVal([string]$Key, [string]$Default) {
    if (Test-Path ".env") {
        $m = Select-String -Path ".env" -Pattern "^\s*$Key\s*=\s*(.+)$" | Select-Object -Last 1
        if ($m) { return $m.Matches[0].Groups[1].Value.Trim().Trim('"', "'") }
    }
    return $Default
}

$pgUser     = Get-DotEnvVal "POSTGRES_USER" "nahdi_rag"
$pgDb       = Get-DotEnvVal "POSTGRES_DB" "nahdi_rag_db"
$qdrantUrl  = "http://127.0.0.1:6333"
$collection = Get-DotEnvVal "QDRANT_COLLECTION_NAME" "nahdi_pharmacy_kb"
$qdrantKey  = Get-DotEnvVal "QDRANT_API_KEY" ""

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$targetDir = Join-Path (Get-Location).Path (Join-Path $BackupRoot $timestamp)
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null

Write-Host "=== Starting Nahdi RAG Backup -> $targetDir ===" -ForegroundColor Cyan

# 1) PostgreSQL binary-safe custom dump (-Fc)
$pgRunning = (docker inspect -f "{{.State.Running}}" nahdi-postgres 2>$null)
if ($pgRunning -eq "true") {
    $tmpInside = "/tmp/nahdi_pg_${timestamp}.dump"
    $pgOut = Join-Path $targetDir "postgres_${pgDb}.dump"
    docker exec nahdi-postgres pg_dump -U $pgUser -d $pgDb -Fc -f $tmpInside
    if ($LASTEXITCODE -ne 0) { throw "pg_dump failed." }
    docker cp "nahdi-postgres:$tmpInside" $pgOut
    docker exec nahdi-postgres rm -f $tmpInside
    Write-Host "[OK] PostgreSQL backup saved: $(Split-Path $pgOut -Leaf)" -ForegroundColor Green
} else {
    Write-Host "[SKIP] nahdi-postgres container is not running." -ForegroundColor Yellow
}

# 2) Qdrant collection snapshot via REST API
$qdrantRunning = (docker inspect -f "{{.State.Running}}" nahdi-qdrant 2>$null)
if ($qdrantRunning -eq "true") {
    $headers = @{}
    if (-not [string]::IsNullOrWhiteSpace($qdrantKey)) { $headers["api-key"] = $qdrantKey }
    try {
        $snapResp = Invoke-RestMethod -Method Post -Uri "$qdrantUrl/collections/$collection/snapshots" -Headers $headers -TimeoutSec 60
        $snapName = $snapResp.result.name
        if ($snapName) {
            $qOut = Join-Path $targetDir "qdrant_${collection}.snapshot"
            Invoke-WebRequest -Uri "$qdrantUrl/collections/$collection/snapshots/$snapName" -Headers $headers -OutFile $qOut -TimeoutSec 120
            Invoke-RestMethod -Method Delete -Uri "$qdrantUrl/collections/$collection/snapshots/$snapName" -Headers $headers -TimeoutSec 30 | Out-Null
            Write-Host "[OK] Qdrant snapshot saved: $(Split-Path $qOut -Leaf)" -ForegroundColor Green
        }
    } catch {
        Write-Host "[WARN] Qdrant snapshot skipped (collection '$collection' may not exist yet): $($_.Exception.Message)" -ForegroundColor Yellow
    }
} else {
    Write-Host "[SKIP] nahdi-qdrant container is not running." -ForegroundColor Yellow
}

# 3) Write SHA-256 integrity manifest
$files = Get-ChildItem -Path $targetDir -File | Where-Object { $_.Name -ne "SHA256SUMS.txt" }
if ($files) {
    $hashes = $files | ForEach-Object {
        $h = (Get-FileHash -Path $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$h  $($_.Name)"
    }
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText((Join-Path $targetDir "SHA256SUMS.txt"), ($hashes -join "`n") + "`n", $utf8)
    Write-Host "[OK] SHA256SUMS.txt generated." -ForegroundColor Green
}

# 4) Enforce retention policy (keep latest N backups)
$rootPath = Join-Path (Get-Location).Path $BackupRoot
$oldDirs = Get-ChildItem -Path $rootPath -Directory | Sort-Object Name -Descending | Select-Object -Skip $KeepLast
foreach ($d in $oldDirs) {
    Remove-Item -Path $d.FullName -Recurse -Force
    Write-Host "[PRUNED] Old backup removed: $($d.Name)" -ForegroundColor DarkGray
}

Write-Host "=== Backup completed ===" -ForegroundColor Cyan
