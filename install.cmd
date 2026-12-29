@echo off
setlocal enabledelayedexpansion
echo === HarnessXGate One-Command Installer (Windows CMD) ===

where python >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python 3.10+ is required. Install it from https://www.python.org/downloads/ and re-run.
  exit /b 1
)

set "REPO_URL=https://github.com/Eli-Mira/HarnessXGate"

powershell -NoProfile -Command "$raw=$env:HARNESSXGATE_REF; $r=if ([string]::IsNullOrWhiteSpace($raw)) { 'v2.0.0' } else { $raw.Trim() }; if ($r -notmatch '^[A-Za-z0-9._/-]+$' -or $r.StartsWith('-') -or $r.Contains('..')) { Write-Error ('Invalid HARNESSXGATE_REF: ' + $r); exit 1 }; $s=($env:HARNESSXGATE_ARCHIVE_SHA256 -replace '\s','').ToLowerInvariant(); if ($s -and $s -notmatch '^[0-9a-f]{64}$') { Write-Error 'HARNESSXGATE_ARCHIVE_SHA256 must be a 64-character hex SHA-256 digest.'; exit 1 }"
if errorlevel 1 exit /b 1

if "!HARNESSXGATE_REF!"=="" (
  set "REF=v2.0.0"
) else (
  set "REF=!HARNESSXGATE_REF!"
)
set "EXPECTED_SHA=!HARNESSXGATE_ARCHIVE_SHA256!"

set "INSTALL_DIR=%USERPROFILE%\.harnessxgate\app"
set "BIN_DIR=%USERPROFILE%\.harnessxgate\bin"
if not exist "%BIN_DIR%" mkdir "%BIN_DIR%"

set "USE_ARCHIVE=0"
if not "%EXPECTED_SHA%"=="" set "USE_ARCHIVE=1"
where git >nul 2>&1
if errorlevel 1 set "USE_ARCHIVE=1"

if "%USE_ARCHIVE%"=="0" (
  echo Installing HarnessXGate @ %REF%...
  if exist "%INSTALL_DIR%\.git" (
    git -C "%INSTALL_DIR%" fetch --depth 1 origin "%REF%" || exit /b 1
    git -C "%INSTALL_DIR%" checkout --detach FETCH_HEAD || exit /b 1
  ) else (
    if exist "%INSTALL_DIR%" rmdir /s /q "%INSTALL_DIR%"
    mkdir "%INSTALL_DIR%"
    git -C "%INSTALL_DIR%" init -q || exit /b 1
    git -C "%INSTALL_DIR%" remote add origin "%REPO_URL%.git" || exit /b 1
    git -C "%INSTALL_DIR%" fetch --depth 1 origin "%REF%" || exit /b 1
    git -C "%INSTALL_DIR%" checkout --detach FETCH_HEAD || exit /b 1
  )
) else (
  echo Downloading HarnessXGate archive @ %REF%...
  set "TMP_ZIP=%TEMP%\hxg-%RANDOM%-%RANDOM%.zip"
  set "TMP_EXT=%TEMP%\hxg_extract_%RANDOM%_%RANDOM%"
  curl -fsSL "%REPO_URL%/archive/%REF%.zip" -o "!TMP_ZIP!"
  if errorlevel 1 (
    if exist "!TMP_ZIP!" del /f /q "!TMP_ZIP!"
    echo [ERROR] Failed to download archive for %REF%. >&2
    exit /b 1
  )
  if not "%EXPECTED_SHA%"=="" (
    powershell -NoProfile -Command "$expected=($env:EXPECTED_SHA -replace '\s','').ToLowerInvariant(); $actual=(Get-FileHash -Algorithm SHA256 -Path $env:TMP_ZIP).Hash.ToLowerInvariant(); if ($actual -ne $expected) { Write-Error ('Archive SHA-256 mismatch! Expected: ' + $expected + ', Actual: ' + $actual); exit 1 }; Write-Host '[OK] Archive SHA-256 verified.'"
    if errorlevel 1 (
      if exist "!TMP_ZIP!" del /f /q "!TMP_ZIP!"
      exit /b 1
    )
  )
  powershell -NoProfile -Command "$ErrorActionPreference='Stop'; Expand-Archive -Force -Path $env:TMP_ZIP -DestinationPath $env:TMP_EXT; $root=Get-ChildItem -Directory -Path $env:TMP_EXT | Select-Object -First 1; if (-not $root) { throw 'Downloaded archive did not contain a top-level directory.' }; if (Test-Path $env:INSTALL_DIR) { Remove-Item -Recurse -Force $env:INSTALL_DIR }; Move-Item $root.FullName $env:INSTALL_DIR"
  set "EXT_RC=!ERRORLEVEL!"
  if exist "!TMP_ZIP!" del /f /q "!TMP_ZIP!"
  if exist "!TMP_EXT!" rmdir /s /q "!TMP_EXT!"
  if not "!EXT_RC!"=="0" exit /b !EXT_RC!
)

(
  echo @echo off
  echo set "PYTHONPATH=%INSTALL_DIR%;%%PYTHONPATH%%"
  echo python -m harnessxgate %%*
) > "%BIN_DIR%\hxg.cmd"
copy /y "%BIN_DIR%\hxg.cmd" "%BIN_DIR%\harnessxgate.cmd" >nul

powershell -NoProfile -Command "$b=$env:BIN_DIR; $p=[Environment]::GetEnvironmentVariable('Path','User'); if ($p -notlike ('*'+$b+'*')) { [Environment]::SetEnvironmentVariable('Path', ($p.TrimEnd(';')+';'+$b), 'User') }"
set "PATH=%BIN_DIR%;%PATH%"

echo.
echo [OK] HarnessXGate (%REF%) installed!
echo Starting the Web Dashboard at http://127.0.0.1:7878 ...
echo (Next time, just type: hxg)
echo.
call "%BIN_DIR%\hxg.cmd" ui
