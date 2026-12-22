# The Windows smoke (portability.yml; contract Part 11, D19.5). Windows PowerShell 5.1 and
# PowerShell 7 each run it in a fresh profile: it installs ml the way a person does
# (irm <Installer> | iex, with ML_SOURCE set by the workflow), then runs what a new user runs.
# It stops at the first failure, with exit code 1. It runs in PowerShell 7 on macOS and Linux too,
# which is how the installer was tried before Windows CI.
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingInvokeExpression', '', Justification = 'It runs irm | iex as a person does.')]
param(
  [Parameter(Mandatory = $true)] [string]$Installer,
  [Parameter(Mandatory = $true)] [string]$Work
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$OnWindows = $env:OS -eq 'Windows_NT'

function Invoke-Step([string]$Name, [scriptblock]$Block) {
  Write-Output "::group::$Name"
  $global:LASTEXITCODE = 0
  # Continue while it runs: Windows PowerShell 5.1 turns a program's stderr into errors when output
  # is redirected, as here, and Stop would end the smoke at a warning. The exit code decides.
  $ErrorActionPreference = 'Continue'
  & $Block
  $code = $global:LASTEXITCODE
  $ErrorActionPreference = 'Stop'
  Write-Output '::endgroup::'
  if ($code -ne 0) { throw "$Name failed with exit code $code." }
}

Write-Output "PowerShell $($PSVersionTable.PSVersion) ($($PSVersionTable.PSEdition)), ML_TODAY=$env:ML_TODAY"
Invoke-Step "irm $Installer | iex" { Invoke-RestMethod -Uri $Installer -ErrorAction Stop | Invoke-Expression }
$ml = (Get-Command ml -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $ml) { throw "install.ps1 didn't put ml on this window's PATH." }
Invoke-Step 'ml --version' { ml --version }
if (Select-String -LiteralPath (Join-Path $env:ML_SOURCE 'pyproject.toml') -Pattern '^metric-layer = ' -Quiet) {
  Invoke-Step 'metric-layer --version' { metric-layer --version }
} else {
  Write-Output "::notice title=windows-smoke::This commit has no metric-layer command yet (PP-pypi adds it, U60), so metric-layer --version was skipped."
}

New-Item -ItemType Directory -Force -Path $Work | Out-Null
Set-Location -LiteralPath $Work
Invoke-Step 'ml setup demo' { ml setup demo }
Set-Location -LiteralPath (Join-Path $Work 'demo')
Invoke-Step 'ml build' { ml build }
Invoke-Step 'ml query gross_adds --by brand__name --last 30' { ml query gross_adds --by brand__name --last 30 }
Invoke-Step 'ml run build --events ..\events.jsonl' { ml run build --events (Join-Path $Work 'events.jsonl') }
$events = @(Get-Content -LiteralPath (Join-Path $Work 'events.jsonl') -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json })
if ($events.Count -lt 1) { throw 'ml run --events wrote no events.' }
Write-Output "ml run wrote $($events.Count) events."
Invoke-Step 'ml bundle ..\bundle' { ml bundle (Join-Path $Work 'bundle') }

# ml dev, stopped the way oscompat.terminate_tree stops a process, by the Python ml runs in.
$uv = (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $uv) { $uv = Join-Path $HOME '.local\bin\uv.exe' }
$tools = (& $uv tool dir | Out-String).Trim()
$python = if ($OnWindows) { Join-Path $tools 'metric-layer\Scripts\python.exe' } else { Join-Path $tools 'metric-layer/bin/python' }
$driver = Join-Path $env:ML_SOURCE 'tests/fixtures/windows/dev_smoke.py'
Invoke-Step 'ml dev: /api/health, /assets/ml.js, MCP initialize, then stop it' {
  & $python $driver $ml (Join-Path $Work 'demo')
}
Write-Output 'The smoke passed.'
