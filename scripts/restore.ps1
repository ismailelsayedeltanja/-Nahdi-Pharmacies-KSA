<#
.SYNOPSIS
    Verifies SHA-256 checksums and restores PostgreSQL and/or Qdrant from a backup folder.
.EXAMPLE
    .\scripts\restore.ps1 -BackupDir "backups\20261229_210000"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupDir,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $BackupDir)) { throw "Backup directory not found: $BackupDir" }

# 1) Verify SHA-256 checksums before touching any live data
$manifest = Join-Path $BackupDir "SHA256SUMS.txt"
if (Test-Path $manifest) {
    Write-Host "=== Verifying SHA-256 checksums ===" -ForegroundColor Cyan
    foreach ($line in (Get-Content $manifest)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $parts = $line -split '\s+', 2
        $expected = $parts[0].Trim().ToLowerInvariant()
        $fileName = $parts[1].Trim()
        $filePath = Join-Path $BackupDir $fileName
        if (-not (Test-Path $filePath)) { throw "Missing backup file: $fileName" }
        $actual = (Get-FileHash -Path $filePath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected) { throw "Checksum mismatch for $fileName!" }
        Write-Host "[OK] $fileName verified." -ForegroundColor Green
    }
}

if (-not $Force) {
    $ans = Read-Host "This will OVERWRITE current PostgreSQL/Qdrant data from '$BackupDir'. Type YES to continue"
    if ($ans -ne "YES") { Write-Host "Restore cancelled." -ForegroundColor Yellow; exit 0 }
}

function Get-DotEnvVal([string]$Key, [string]$Default) {
    if (Test-Path ".env") {
        $m = Select-String -Path ".env" -Pattern "^\s*$Key\s*=\s*(.+)$" | Select-Object -Last 1
        if ($m) { return $m.Matches[0].Groups[1].Value.Trim().Trim('"', "'") }
    }
    return $Default
}

$pgUser     = Get-DotEnvVal "POSTGRES_USER" "nahdi_rag"
$pgDb       = Get-DotEnvVal "POSTGRES_DB" "nahdi_rag_db"
$collection = Get-DotEnvVal "QDRANT_COLLECTION_NAME" "nahdi_pharmacy_kb"
$qdrantKey  = Get-DotEnvVal "QDRANT_API_KEY" ""

# 2) Restore PostgreSQL dump if present
$pgDump = Get-ChildItem -Path $BackupDir -Filter "postgres_*.dump" | Select-Object -First 1
if ($pgDump) {
    Write-Host "`n=== Restoring PostgreSQL ($pgDb) ===" -ForegroundColor Cyan
    $tmpInside = "/tmp/nahdi_restore.dump"
    docker cp $pgDump.FullName "nahdi-postgres:$tmpInside"
    docker exec nahdi-postgres pg_restore -U $pgUser -d $pgDb --clean --if-exists --no-owner $tmpInside
    docker exec nahdi-postgres rm -f $tmpInside
    Write-Host "[OK] PostgreSQL restored." -ForegroundColor Green
}

# 3) Restore Qdrant snapshot if present
$qSnap = Get-ChildItem -Path $BackupDir -Filter "qdrant_*.snapshot" | Select-Object -First 1
if ($qSnap) {
    Write-Host "`n=== Restoring Qdrant collection ($collection) ===" -ForegroundColor Cyan
    $curlArgs = @("-fsS", "-X", "POST", "http://127.0.0.1:6333/collections/$collection/snapshots/upload?priority=snapshot", "-F", "snapshot=@$($qSnap.FullName)")
    if (-not [string]::IsNullOrWhiteSpace($qdrantKey)) { $curlArgs = @("-H", "api-key: $qdrantKey") + $curlArgs }
    & curl.exe @curlArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Qdrant snapshot restore failed." }
    Write-Host "[OK] Qdrant restored." -ForegroundColor Green
}

Write-Host "`n=== Restore completed ===" -ForegroundColor Cyan
