# Installs ml, the metric-layer command, with uv. Safe to run again to upgrade.
# Usage: powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"
#
# Optional variables: ML_VERSION (a tag, branch or commit), ML_FROM (git or pypi), ML_EXTRAS
# (snowflake), ML_PYTHON (the Python uv uses), ML_SOURCE (a local folder, for CI and testing a
# branch), ML_NO_MODIFY_PATH (keep the uv installer from changing PATH). See docs/windows.md.
#
# This file is pure ASCII, because Windows PowerShell 5.1 may decode a download in a legacy code
# page, and it never calls exit: irm | iex runs it inside your own PowerShell window. A failed
# install leaves $LASTEXITCODE at 1.
function Install-Ml {
  [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingWriteHost', '', Justification = 'An installer talks to the person running it.')]
  param()
  # Continue, not Stop: Windows PowerShell 5.1 turns a program's stderr into errors when output is
  # redirected, and Stop would end the install at uv's first progress line. Each step checks itself.
  $ErrorActionPreference = 'Continue'
  $PSNativeCommandUseErrorActionPreference = $false
  $Version = if ($env:ML_VERSION) { $env:ML_VERSION } else { 'v0.4.1' }
  # GitHub, until metric-layer is ours on PyPI: before that, anyone could publish under the name there.
  $From = if ($env:ML_FROM) { $env:ML_FROM } else { 'git' }
  $Repo = 'https://github.com/metric-layer/metric-layer'
  $OnWindows = $env:OS -eq 'Windows_NT'

  function Write-Failure([string]$Sentence) {
    Write-Host "  $Sentence"
    Set-Variable -Name LASTEXITCODE -Value 1 -Scope Global
  }

  # Runs a program that writes straight to this window (or wherever its output goes), never through
  # PowerShell's error stream, and returns its exit code.
  function Invoke-Program([string]$File, [string[]]$Arguments) {
    $quoted = foreach ($argument in $Arguments) {
      if ($argument -match '[\s"]') { '"' + ($argument -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"' } else { $argument }
    }
    $process = Start-Process -FilePath $File -ArgumentList $quoted -NoNewWindow -PassThru
    $null = $process.Handle  # keeps the exit code readable after it ends
    $process.WaitForExit()
    $process.ExitCode
  }

  # Windows on Arm: dbt has no Arm64 build, so ml uses the x64 Python, which Windows emulates. The
  # registry says what the machine is, even from an emulated PowerShell.
  $machine = $env:PROCESSOR_ARCHITECTURE
  if ($OnWindows) {
    $key = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
    $native = (Get-ItemProperty -Path $key -Name PROCESSOR_ARCHITECTURE -ErrorAction SilentlyContinue).PROCESSOR_ARCHITECTURE
    if ($native) { $machine = $native }
  }
  $Arm = $machine -eq 'ARM64'
  $Python = if ($env:ML_PYTHON) { $env:ML_PYTHON } elseif ($Arm) { 'cpython-3.12-windows-x86_64' } else { '3.12' }

  $uv = (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
  if (-not $uv) {
    Write-Host '  Installing uv, the Python package manager ml uses (astral.sh/uv)...'
    $before = $env:UV_NO_MODIFY_PATH
    if ($env:ML_NO_MODIFY_PATH) { $env:UV_NO_MODIFY_PATH = '1' }
    $shell = Join-Path $PSHOME $(if ($PSVersionTable.PSEdition -eq 'Core') { 'pwsh.exe' } else { 'powershell.exe' })
    $null = Invoke-Program $shell @('-NoProfile', '-ExecutionPolicy', 'ByPass', '-Command', 'irm https://astral.sh/uv/install.ps1 | iex')
    $env:UV_NO_MODIFY_PATH = $before
    # Where uv's installer puts uv.exe, in its own order, under every form of home.
    $folders = @($env:UV_INSTALL_DIR, $env:XDG_BIN_HOME)
    if ($env:XDG_DATA_HOME) { $folders += Join-Path $env:XDG_DATA_HOME '..\bin' }
    foreach ($home_ in @($HOME, $env:USERPROFILE, "$env:HOMEDRIVE$env:HOMEPATH")) {
      if ($home_) { $folders += Join-Path $home_ '.local\bin' }
    }
    foreach ($folder in $folders) {
      if ($folder -and (Test-Path -LiteralPath (Join-Path $folder 'uv.exe'))) { $uv = Join-Path $folder 'uv.exe'; break }
    }
    if (-not $uv) { Write-Failure "uv didn't install. See https://docs.astral.sh/uv/ and run this again."; return }
  }

  if ($env:ML_SOURCE) {
    $folder = (Resolve-Path -LiteralPath $env:ML_SOURCE -ErrorAction SilentlyContinue).Path
    if (-not $folder) { Write-Failure "ML_SOURCE is $env:ML_SOURCE, and there is no such folder."; return }
    # file:///C:/Users/... on Windows, with spaces and accents escaped. A plain [Uri] cast would take
    # /Users/... on macOS for a relative address.
    $spec = "metric-layer @ $([System.Uri]::new($folder, [System.UriKind]::Absolute).AbsoluteUri)"
    $Version = $folder
  } elseif ($From -eq 'git') {
    $spec = "metric-layer @ git+$Repo@$Version"
  } else {
    # Between a tag and its PyPI release (and for branches and commits), PyPI doesn't have it: ask
    # first, and install from GitHub then. Any other failure is said as it is.
    $release = $Version.TrimStart('v')
    $spec = "metric-layer==$release"
    try {
      $null = Invoke-RestMethod -Uri "https://pypi.org/pypi/metric-layer/$release/json" -TimeoutSec 30 -ErrorAction Stop
    } catch {
      if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 404) {
        Write-Host "  $Version isn't on PyPI yet; installing from GitHub instead."
        $spec = "metric-layer @ git+$Repo@$Version"
      }
    }
  }
  if ($env:ML_EXTRAS) { $spec = $spec -replace '^metric-layer', "metric-layer[$($env:ML_EXTRAS)]" }

  if ($Arm -and -not $env:ML_PYTHON) { Write-Host '  Windows on Arm: using the x64 Python, because dbt has no Arm64 build yet.' }
  Write-Host "  Installing ml ($Version) with Python $Python..."
  $code = Invoke-Program $uv @('tool', 'install', '--force', '--python', $Python, $spec)
  if ($code -ne 0) {
    if ($Arm -and $Python -notmatch 'x86_64|x64|amd64') {
      Write-Failure 'On Windows on Arm, ml needs the x64 Python, because dbt has no Arm64 build yet. Remove ML_PYTHON, or set it to cpython-3.12-windows-x86_64, and run this again.'
    } else {
      Write-Failure 'uv could not install ml. The lines above say why.'
    }
    return
  }

  $bin = (& $uv tool dir --bin | Out-String).Trim()
  $sep = [System.IO.Path]::PathSeparator
  $onPath = @($env:PATH -split $sep | ForEach-Object { $_.TrimEnd('\', '/') }) -contains $bin.TrimEnd('\', '/')
  if (-not $onPath) {
    $env:PATH = "$bin$sep$env:PATH"  # this window can run ml now
    $saved = if ($OnWindows) { [Environment]::GetEnvironmentVariable('PATH', 'User') } else { '' }
    if (@("$saved" -split $sep | ForEach-Object { $_.TrimEnd('\', '/') }) -contains $bin.TrimEnd('\', '/')) {
      Write-Host '  Open a new terminal to use ml in it too.'
    } else {
      Write-Host "  Add $bin to your PATH (run: uv tool update-shell), then open a new terminal."
    }
  }
  $ml = Join-Path $bin $(if ($OnWindows) { 'ml.exe' } else { 'ml' })
  if (-not (Test-Path -LiteralPath $ml)) { Write-Failure "uv installed ml, but $ml isn't there. Run: uv tool list"; return }
  & $ml --version
  Write-Host ''
  Write-Host '  Next:'
  Write-Host '    ml setup my-project'
  Write-Host '    cd my-project'
  Write-Host '    ml build'
  Write-Host '    ml dev        # http://localhost:4000'
  Write-Host ''
}
Install-Ml
