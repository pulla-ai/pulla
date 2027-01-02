<#
.SYNOPSIS
  One-line native Windows installer for Pulla (default: lightweight local mode via uv; optional -Docker).
.EXAMPLE
  irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1 | iex
.EXAMPLE
  & ([scriptblock]::Create((irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1))) -Mirror cn
#>
param(
  [switch]$Docker,
  [switch]$Local,
  [switch]$WithBrowser,
  [switch]$Slim,
  [switch]$NoBrowser,
  [switch]$NoStart,
  [ValidateSet('auto', 'cn', 'global')]
  [string]$Mirror = 'auto',
  [string]$Version = '',
  [int]$Port = 8780,
  [string]$Repo = 'pulla-ai/pulla'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
try {
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {}

$CnPyPiIndex = 'https://mirrors.aliyun.com/pypi/simple/'
$CnGhProxy = 'https://ghfast.top'
$DefaultCnRegistry = 'crpi-2lcw25yiy0oboodr.cn-hangzhou.personal.cr.aliyuncs.com/pulla-ai'
$PullaHome = if ($env:PULLA_HOME) { $env:PULLA_HOME } else { Join-Path $HOME '.pulla' }
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Utf8NoBom([string]$Path, [string]$Content) {
  $parent = Split-Path -Parent $Path
  if ($parent -and -not (Test-Path $parent)) {
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
  }
  [System.IO.File]::WriteAllText($Path, $Content, $Utf8NoBom)
}

function Test-UseCnMirror {
  if ($Mirror -eq 'cn') { return $true }
  if ($Mirror -eq 'global') { return $false }
  try {
    $null = Invoke-WebRequest -Uri 'https://ghcr.io/v2/' -TimeoutSec 4 -UseBasicParsing -ErrorAction Stop
    return $false
  } catch {
    # ghcr.io/v2/ normally returns HTTP 401 when reachable; only fall back to CN on network/DNS failure.
    if ($_.Exception -and ($_.Exception.PSObject.Properties['Response']) -and $_.Exception.Response) {
      return $false
    }
    return $true
  }
}

function Add-LocalBinToPath {
  $localBin = Join-Path $HOME '.local\bin'
  $cargoBin = Join-Path $HOME '.cargo\bin'
  foreach ($dir in @($localBin, $cargoBin)) {
    if ((Test-Path $dir) -and ($env:Path -notlike "*$dir*")) {
      $env:Path = "$dir;$env:Path"
    }
  }
}

function Ensure-Uv {
  Add-LocalBinToPath
  if (Get-Command uv -ErrorAction SilentlyContinue) { return }
  Write-Host 'Installing uv (Python runtime & package manager)...'
  irm https://astral.sh/uv/install.ps1 | iex
  Add-LocalBinToPath
  if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw 'uv installation completed, but uv was not found in PATH. Restart PowerShell and rerun.'
  }
}

function Stop-RunningPulla {
  Add-LocalBinToPath
  $pidFile = Join-Path $PullaHome 'pulla.pid'
  $runningPid = 0
  $wasRunning = $false
  if (Test-Path $pidFile) {
    try {
      $rawPid = (Get-Content $pidFile -Raw -ErrorAction SilentlyContinue).Trim()
      if ($rawPid -match '^\d+$') {
        $runningPid = [int]$rawPid
        if (Get-Process -Id $runningPid -ErrorAction SilentlyContinue) { $wasRunning = $true }
      }
    } catch {}
  }
  if (Get-Command pulla -ErrorAction SilentlyContinue) {
    try {
      Write-Host 'Stopping running Pulla service before upgrade...'
      & pulla stop *> $null
    } catch {}
  }
  if ($runningPid -gt 0) {
    for ($i = 0; $i -lt 40; $i++) {
      if (-not (Get-Process -Id $runningPid -ErrorAction SilentlyContinue)) { break }
      Start-Sleep -Milliseconds 250
    }
  }
  return $wasRunning
}

function Get-UvToolPullaDir {
  try {
    $root = (& uv tool dir 2>$null | Select-Object -First 1)
    if ($root -and $root.Trim()) { return (Join-Path $root.Trim() 'pulla') }
  } catch {}
  if ($env:UV_TOOL_DIR) { return (Join-Path $env:UV_TOOL_DIR 'pulla') }
  if ($env:APPDATA) { return (Join-Path $env:APPDATA 'uv\tools\pulla') }
  return ''
}

function Install-PullaLocalTool([string]$Python, [string]$InstallSpec) {
  $wasRunning = Stop-RunningPulla
  $toolDir = Get-UvToolPullaDir
  $toolPython = if ($toolDir) { Join-Path $toolDir 'Scripts\python.exe' } else { '' }
  $hasExisting = ($toolDir -and (Test-Path $toolDir) -and $toolPython -and (Test-Path $toolPython))

  if (-not $hasExisting) {
    & uv tool install --force --python $Python $InstallSpec
    if ($LASTEXITCODE -ne 0) { throw 'Pulla installation failed.' }
    return
  }

  # Test whether the existing tool directory can be replaced cleanly without
  # deleting a single file. On Windows, Move-Item on the same volume fails
  # atomically if another process holds a file lock or has its working
  # directory inside the tool folder (avoiding uv --force partial deletion).
  $backupDir = "$toolDir.bak.$(Get-Date -Format 'yyyyMMddHHmmss').$PID"
  $moved = $false
  $moveErr = ''
  try {
    # Use .NET Directory.Move directly (Win32 MoveFileW), which is strictly atomic
    # on the same volume and never falls back to partial copy-and-delete like Move-Item.
    [System.IO.Directory]::Move($toolDir, $backupDir)
    $moved = $true
  } catch {
    $moveErr = $_.Exception.Message
  }

  if ($moved) {
    try {
      & uv tool install --force --python $Python $InstallSpec
      if ($LASTEXITCODE -ne 0) { throw 'uv tool install failed.' }
    } catch {
      if (Test-Path $toolDir) {
        Remove-Item -Recurse -Force $toolDir -ErrorAction SilentlyContinue
      }
      if (-not (Test-Path $toolDir) -and (Test-Path $backupDir)) {
        try {
          [System.IO.Directory]::Move($backupDir, $toolDir)
          Write-Warning "Upgrade failed; restored previous Pulla installation at $toolDir."
        } catch {
          Write-Warning "Upgrade failed and automatic restore could not move $backupDir back to $toolDir."
        }
      }
      throw 'Pulla installation failed; previous installation preserved.'
    }
    if (Test-Path $backupDir) {
      Remove-Item -Recurse -Force $backupDir -ErrorAction SilentlyContinue
    }
    return
  }

  # Directory is locked by another process (e.g., an open shell or agent whose
  # working directory is inside $toolDir). Do NOT run 'uv tool install --force'
  # or 'uv pip install --reinstall-package pulla', as both delete files inside
  # site-packages before failing with os error 32. Because Directory.Move failed
  # atomically, zero files were modified and the existing installation is intact.
  if ($wasRunning -and (Get-Command pulla -ErrorAction SilentlyContinue)) {
    try { & pulla start --port $Port *> $null } catch {}
  }
  throw "Cannot upgrade Pulla because $toolDir is currently in use by another process ($moveErr). No files were deleted and your existing Pulla installation remains intact. Close any terminal or process using $toolDir and rerun."
}

function Write-PullaConfig([string]$Mode, [string]$ComposeDir, [string]$DataDir, [string]$EffectiveMirror, [string]$BrowserMode = 'auto') {
  $logsDir = Join-Path $PullaHome 'logs'
  New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
  if ($Mode -eq 'local') {
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
  }
  $cfg = [ordered]@{
    mode        = $Mode
    host        = '127.0.0.1'
    port        = $Port
    data_dir    = $DataDir
    compose_dir = $ComposeDir
    browser     = $BrowserMode
    mirror      = $EffectiveMirror
    repo        = $Repo
  }
  $cfgPath = Join-Path $PullaHome 'config.json'
  $jsonText = ($cfg | ConvertTo-Json -Depth 4) + "`n"
  Write-Utf8NoBom -Path $cfgPath -Content $jsonText
}

function Resolve-WheelUrl([bool]$UseCn) {
  if ($env:PULLA_WHEEL_URL) { return $env:PULLA_WHEEL_URL }
  $rawUrl = ''
  if ($Version) {
    $verNum = $Version.TrimStart('v')
    $rawUrl = "https://github.com/$Repo/releases/download/$Version/pulla-$verNum-py3-none-any.whl"
  } else {
    $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest" -TimeoutSec 20
    foreach ($asset in $release.assets) {
      if ($asset.name -like 'pulla-*.whl' -and $asset.browser_download_url) {
        $rawUrl = [string]$asset.browser_download_url
        break
      }
    }
  }
  if (-not $rawUrl) {
    throw "No wheel asset found in the latest GitHub release of $Repo."
  }
  $ghProxy = if ($env:PULLA_GH_PROXY) { $env:PULLA_GH_PROXY } elseif ($UseCn) { $CnGhProxy } else { '' }
  if ($ghProxy -and $rawUrl.StartsWith('https://github.com/')) {
    return "$($ghProxy.TrimEnd('/'))/$rawUrl"
  }
  return $rawUrl
}

# Auto-detect existing Docker Compose installation unless -Local or -Docker was explicitly specified.
if (-not $Docker -and -not $Local) {
  $existingCfg = Join-Path $PullaHome 'config.json'
  $defaultComposeDir = if ($env:PULLA_DIR) { $env:PULLA_DIR } else { Join-Path (Get-Location) 'pulla' }
  if (Test-Path $existingCfg) {
    try {
      $parsed = Get-Content $existingCfg -Raw | ConvertFrom-Json
      if ($parsed.mode -eq 'docker') {
        $Docker = $true
        if ($parsed.compose_dir -and -not $env:PULLA_DIR) { $env:PULLA_DIR = [string]$parsed.compose_dir }
        Write-Host "Detected existing Docker installation in $existingCfg; upgrading in Docker mode (pass -Local to install local mode separately)."
      }
    } catch {}
  } elseif ((Test-Path (Join-Path $defaultComposeDir 'docker-compose.yml')) -and (Test-Path (Join-Path $defaultComposeDir '.env'))) {
    $envRaw = Get-Content (Join-Path $defaultComposeDir '.env') -Raw
    if ($envRaw -match '(?m)^PULLA_IMAGE_REGISTRY=') {
      $Docker = $true
      Write-Host "Detected existing Docker installation in $defaultComposeDir; upgrading in Docker mode (pass -Local to install local mode separately)."
    }
  } elseif (-not $env:PULLA_DIR -and (Test-Path '.\docker-compose.yml') -and (Test-Path '.\.env') -and -not (Test-Path '.\pyproject.toml')) {
    $envRaw = Get-Content '.\.env' -Raw
    if ($envRaw -match '(?m)^PULLA_IMAGE_REGISTRY=') {
      $Docker = $true
      $env:PULLA_DIR = (Get-Location).Path
      Write-Host 'Detected existing Docker installation in current directory; upgrading in Docker mode (pass -Local to install local mode separately).'
    }
  }
}

$useCn = Test-UseCnMirror
$effectiveMirror = if ($Mirror -eq 'auto' -and $useCn) { 'cn' } else { $Mirror }

if (-not $Docker) {
  # The SDK ships an x64 CLI. Use x64 CPython under Windows 11 on Arm emulation too.
  $onArm = $env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64'
  $python = if ($onArm) { 'cpython-3.12-windows-x86_64-none' } else { '3.12' }
  Ensure-Uv
  if ($useCn) {
    $env:UV_DEFAULT_INDEX = $CnPyPiIndex
    if (-not $env:UV_PYTHON_INSTALL_MIRROR) {
      $env:UV_PYTHON_INSTALL_MIRROR = "$CnGhProxy/https://github.com/astral-sh/python-build-standalone/releases/download"
    }
  }

  $scriptRoot = if ($PSScriptRoot) { $PSScriptRoot } else { '' }
  $stagedStatic = ''
  try {
    if (-not $env:PULLA_WHEEL_URL -and -not $Version -and $scriptRoot -and (Test-Path (Join-Path $scriptRoot 'pyproject.toml'))) {
      $webDist = Join-Path $scriptRoot 'web\dist'
      $indexHtml = Join-Path $webDist 'index.html'
      $needBuild = (-not (Test-Path $indexHtml)) -or ($env:PULLA_REBUILD_WEB -eq '1')
      if (-not $needBuild) {
        $webSrc = Join-Path $scriptRoot 'web\src'
        if (Test-Path $webSrc) {
          $distTime = (Get-Item $indexHtml).LastWriteTimeUtc
          $newer = Get-ChildItem -Path $webSrc -Recurse -File | Where-Object { $_.LastWriteTimeUtc -gt $distTime } | Select-Object -First 1
          if ($newer) { $needBuild = $true }
        }
      }
      if ($needBuild) {
        if (Get-Command npm -ErrorAction SilentlyContinue) {
          Write-Host 'Building web UI from local checkout...'
          & npm --prefix (Join-Path $scriptRoot 'web') ci
          & npm --prefix (Join-Path $scriptRoot 'web') run build
          & npm --prefix (Join-Path $scriptRoot 'web') run build:mcp-apps
        } else {
          Write-Warning 'web/dist is missing or stale and npm is unavailable; Web UI may be unavailable or outdated.'
        }
      }
      if (Test-Path (Join-Path $webDist 'index.html')) {
        $stagedStatic = Join-Path $scriptRoot 'src\pulla\server\static_dist'
        if (Test-Path $stagedStatic) { Remove-Item -Recurse -Force $stagedStatic }
        Copy-Item -Recurse -Force $webDist $stagedStatic
      }
      $installSpec = "${scriptRoot}[server,harness]"
      Write-Host "Installing Pulla from local checkout: $scriptRoot"
    } else {
      $wheelUrl = Resolve-WheelUrl -UseCn $useCn
      $installSpec = "pulla[server,harness] @ $wheelUrl"
      Write-Host 'Installing Pulla (native Windows local mode, no Docker or WSL required)...'
    }

    Install-PullaLocalTool -Python $python -InstallSpec $installSpec
  } finally {
    if ($stagedStatic -and (Test-Path $stagedStatic)) {
      Remove-Item -Recurse -Force $stagedStatic -ErrorAction SilentlyContinue
    }
  }

  & uv tool update-shell 2>$null | Out-Null
  Add-LocalBinToPath
  $browserCfg = if ($NoBrowser) { 'off' } else { 'auto' }
  Write-PullaConfig -Mode 'local' -ComposeDir '' -DataDir (Join-Path $PullaHome 'data') -EffectiveMirror $effectiveMirror -BrowserMode $browserCfg

  if (-not $NoStart) {
    if ($NoBrowser) {
      & pulla start --port $Port --no-browser
    } else {
      Write-Host 'Starting Pulla (first launch automatically prepares the local browser environment; this may take 40s-3min once, pass -NoBrowser to skip)...'
      & pulla start --port $Port
    }
  } else {
    Write-Host "Pulla installed. Run 'pulla start' to launch (first start also prepares the local browser environment unless --no-browser is passed)."
  }
  exit 0
}

# -- Docker Compose mode (-Docker) -------------------------------------------
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  throw 'Docker CLI not found. Start Docker Desktop for Windows and rerun with -Docker.'
}
& docker info *> $null
if ($LASTEXITCODE -ne 0) {
  throw 'Docker daemon is not running. Start Docker Desktop for Windows and rerun.'
}
& docker compose version *> $null
if ($LASTEXITCODE -ne 0) {
  throw 'Docker Compose v2 plugin not found. Update Docker Desktop for Windows and rerun.'
}

$dir = if ($env:PULLA_DIR) { $env:PULLA_DIR } else { Join-Path (Get-Location) 'pulla' }
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$dir = (Resolve-Path $dir).Path
$composeFile = Join-Path $dir 'docker-compose.yml'
$composeRef = if ($env:PULLA_REF) { $env:PULLA_REF } elseif ($Version) { $Version } else { 'main' }
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/$Repo/$composeRef/docker-compose.yml" -OutFile $composeFile -UseBasicParsing

$envFile = Join-Path $dir '.env'
$composeVersion = if ($Version) { $Version.TrimStart('v') } else { 'latest' }
function Get-RunnerTag([string]$Ver, [bool]$WantFull) {
  if ($WantFull) { return $Ver }
  if ($Ver -eq 'latest') { return 'slim' }
  return "$Ver-slim"
}
function Set-EnvKey([string]$Path, [string]$Key, [string]$Value) {
  $lines = if (Test-Path $Path) { @(Get-Content $Path) } else { @() }
  $updated = $false
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match "^$([regex]::Escape($Key))=") {
      $lines[$i] = "$Key=$Value"
      $updated = $true
      break
    }
  }
  if (-not $updated) { $lines += "$Key=$Value" }
  Write-Utf8NoBom -Path $Path -Content (($lines -join "`n") + "`n")
}
function Get-EnvKey([string]$Path, [string]$Key) {
  if (-not (Test-Path $Path)) { return '' }
  foreach ($line in Get-Content $Path) {
    if ($line -match "^$([regex]::Escape($Key))=(.*)$") { return $Matches[1].Trim() }
  }
  return ''
}
$runnerTag = Get-RunnerTag -Ver $composeVersion -WantFull ([bool]$WithBrowser)

if (-not (Test-Path $envFile)) {
  $registry = if ($env:PULLA_IMAGE_REGISTRY) { $env:PULLA_IMAGE_REGISTRY } elseif ($useCn) { $DefaultCnRegistry } else { "ghcr.io/$($Repo.Split('/')[0])" }
  $postgresImage = if ($useCn) { "$registry/postgres:16-alpine" } else { 'postgres:16-alpine' }
  $dataDir = Join-Path $dir 'data'
  New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
  $hostDataDir = $dataDir -replace '\\', '/'
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  $genHex = {
    $bytes = New-Object byte[] 32
    $rng.GetBytes($bytes)
    ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
  }
  $envLines = @(
    'PULLA_RUNTIME=docker'
    "PULLA_IMAGE_REGISTRY=$registry"
    "PULLA_VERSION=$composeVersion"
    "PULLA_RUNNER_TAG=$runnerTag"
    "POSTGRES_IMAGE=$postgresImage"
    "PULLA_HOST_DATA_DIR=$hostDataDir"
    "PULLA_SECRET_KEY=$(& $genHex)"
    "POSTGRES_PASSWORD=$(& $genHex)"
    'PULLA_RUNNER_UID=1000'
    'PULLA_RUNNER_GID=1000'
    "PULLA_PORT=$Port"
  )
  Write-Utf8NoBom -Path $envFile -Content (($envLines -join "`n") + "`n")
} else {
  if (-not (Get-EnvKey $envFile 'PULLA_RUNTIME')) {
    Set-EnvKey $envFile 'PULLA_RUNTIME' 'docker'
  }
  $existingVersion = Get-EnvKey $envFile 'PULLA_VERSION'
  $existingRunnerTag = Get-EnvKey $envFile 'PULLA_RUNNER_TAG'
  $effectiveVersion = if ($Version) { $composeVersion } elseif ($existingVersion) { $existingVersion } else { 'latest' }
  if ($Version) {
    Set-EnvKey $envFile 'PULLA_VERSION' $effectiveVersion
  }
  if ($WithBrowser) {
    $runnerTag = Get-RunnerTag -Ver $effectiveVersion -WantFull $true
    Set-EnvKey $envFile 'PULLA_RUNNER_TAG' $runnerTag
  } elseif ($Slim) {
    $runnerTag = Get-RunnerTag -Ver $effectiveVersion -WantFull $false
    Set-EnvKey $envFile 'PULLA_RUNNER_TAG' $runnerTag
  } elseif (-not $existingRunnerTag) {
    $runnerTag = Get-RunnerTag -Ver $effectiveVersion -WantFull $true
    Set-EnvKey $envFile 'PULLA_RUNNER_TAG' $runnerTag
    Write-Host "Preserved full runner image (PULLA_RUNNER_TAG=$runnerTag) for existing installation. Pass -Slim to switch to the browser-free runner."
  } elseif ($Version) {
    $isSlim = $existingRunnerTag -like '*slim'
    $runnerTag = Get-RunnerTag -Ver $effectiveVersion -WantFull (-not $isSlim)
    Set-EnvKey $envFile 'PULLA_RUNNER_TAG' $runnerTag
  } else {
    $runnerTag = $existingRunnerTag
  }
}

Write-PullaConfig -Mode 'docker' -ComposeDir $dir -DataDir (Join-Path $dir 'data') -EffectiveMirror $effectiveMirror

# Best-effort: install lightweight 0-dependency pulla CLI when uv is available.
Add-LocalBinToPath
if (-not (Get-Command pulla -ErrorAction SilentlyContinue) -and (Get-Command uv -ErrorAction SilentlyContinue)) {
  try {
    $cliWheel = Resolve-WheelUrl -UseCn $useCn
    & uv tool install --force "pulla @ $cliWheel" *> $null
    & uv tool update-shell 2>$null | Out-Null
  } catch {}
}

Push-Location $dir
try {
  & docker compose pull
  if (-not $NoStart) {
    & docker compose up -d
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
      try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/readyz" -TimeoutSec 4 -UseBasicParsing
        if ($resp.StatusCode -eq 200) { $ready = $true; break }
      } catch {}
      Start-Sleep -Seconds 2
    }
    if (-not $ready) {
      throw "Readiness timed out. Inspect 'docker compose logs pulla postgres' in $dir"
    }
    Write-Host "Pulla is ready at http://localhost:$Port (mode=docker, runner=$runnerTag)"
  }
} finally {
  Pop-Location
}
