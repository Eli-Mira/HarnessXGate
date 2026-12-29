$ErrorActionPreference = "Stop"
Write-Host "=== HarnessXGate One-Command Installer (PowerShell) ===" -ForegroundColor Cyan

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Error "Python 3.10+ is required. Install from https://www.python.org/downloads/ and re-run."
  exit 1
}

$repoUrl = "https://github.com/Eli-Mira/HarnessXGate"
$ref = if ([string]::IsNullOrWhiteSpace($env:HARNESSXGATE_REF)) { "v2.0.0" } else { $env:HARNESSXGATE_REF.Trim() }
$expectedSha = if ([string]::IsNullOrWhiteSpace($env:HARNESSXGATE_ARCHIVE_SHA256)) { "" } else { ($env:HARNESSXGATE_ARCHIVE_SHA256 -replace '\s', '').ToLowerInvariant() }

if ($ref -notmatch '^[A-Za-z0-9._/-]+$' -or $ref.StartsWith('-') -or $ref.Contains('..')) {
  Write-Error "Invalid HARNESSXGATE_REF: $ref"
  exit 1
}

if ($expectedSha -and $expectedSha -notmatch '^[0-9a-f]{64}$') {
  Write-Error "HARNESSXGATE_ARCHIVE_SHA256 must be a 64-character hex SHA-256 digest."
  exit 1
}

$installDir = Join-Path $env:USERPROFILE ".harnessxgate\app"
$binDir = Join-Path $env:USERPROFILE ".harnessxgate\bin"
New-Item -ItemType Directory -Force -Path $binDir | Out-Null

if (-not $expectedSha -and (Get-Command git -ErrorAction SilentlyContinue)) {
  Write-Host "Installing HarnessXGate @ $ref..."
  if (Test-Path (Join-Path $installDir ".git")) {
    git -C $installDir fetch --depth 1 origin $ref
    if ($LASTEXITCODE -ne 0) { throw "git fetch failed for ref $ref" }
    git -C $installDir checkout --detach FETCH_HEAD
    if ($LASTEXITCODE -ne 0) { throw "git checkout failed for ref $ref" }
  } else {
    if (Test-Path $installDir) { Remove-Item -Recurse -Force $installDir }
    New-Item -ItemType Directory -Force -Path $installDir | Out-Null
    git -C $installDir init -q
    if ($LASTEXITCODE -ne 0) { throw "git init failed" }
    git -C $installDir remote add origin "$repoUrl.git"
    if ($LASTEXITCODE -ne 0) { throw "git remote add failed" }
    git -C $installDir fetch --depth 1 origin $ref
    if ($LASTEXITCODE -ne 0) { throw "git fetch failed for ref $ref" }
    git -C $installDir checkout --detach FETCH_HEAD
    if ($LASTEXITCODE -ne 0) { throw "git checkout failed for ref $ref" }
  }
} else {
  Write-Host "Downloading HarnessXGate archive @ $ref..."
  $zip = Join-Path $env:TEMP ("harnessxgate-" + [Guid]::NewGuid().ToString("N") + ".zip")
  $ext = Join-Path $env:TEMP ("harnessxgate_extract_" + [Guid]::NewGuid().ToString("N"))
  try {
    Invoke-WebRequest -UseBasicParsing -Uri "$repoUrl/archive/$ref.zip" -OutFile $zip
    if ($expectedSha) {
      $actualSha = (Get-FileHash -Algorithm SHA256 -Path $zip).Hash.ToLowerInvariant()
      if ($actualSha -ne $expectedSha) {
        throw "Archive SHA-256 mismatch! Expected: $expectedSha, Actual: $actualSha"
      }
      Write-Host "[OK] Archive SHA-256 verified." -ForegroundColor Green
    }
    Expand-Archive -Force -Path $zip -DestinationPath $ext
    $extractedRoot = Get-ChildItem -Directory -Path $ext | Select-Object -First 1
    if (-not $extractedRoot) {
      throw "Downloaded archive did not contain a top-level directory."
    }
    if (Test-Path $installDir) { Remove-Item -Recurse -Force $installDir }
    Move-Item $extractedRoot.FullName $installDir
  } finally {
    if (Test-Path $zip) { Remove-Item -Force $zip }
    if (Test-Path $ext) { Remove-Item -Recurse -Force $ext }
  }
}

$shim = "@echo off`r`nset `"PYTHONPATH=$installDir;%PYTHONPATH%`"`r`npython -m harnessxgate %*`r`n"
Set-Content -Path (Join-Path $binDir "hxg.cmd") -Value $shim -Encoding ascii
Set-Content -Path (Join-Path $binDir "harnessxgate.cmd") -Value $shim -Encoding ascii

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -notlike "*$binDir*") {
  [Environment]::SetEnvironmentVariable("Path", ($userPath.TrimEnd(";") + ";" + $binDir), "User")
}
$env:Path = "$binDir;$env:Path"

Write-Host "`n[OK] HarnessXGate ($ref) installed! Opening http://127.0.0.1:7878 ..." -ForegroundColor Green
Write-Host "Next time, just type: hxg"
& (Join-Path $binDir "hxg.cmd") ui
