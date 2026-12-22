# A new user's computer, for portability.yml's smoke: their own profile, no uv, no Rust, and only
# Windows, PowerShell and Git on PATH. Dot-source it in a step, so the variables stay set:
#   . tests\fixtures\windows\fresh.ps1 -Folder $env:RUNNER_TEMP\profile -Shell <powershell.exe or pwsh.exe>
param(
  [Parameter(Mandatory = $true)] [string]$Folder,
  [Parameter(Mandatory = $true)] [string]$Shell
)
$roaming = Join-Path $Folder 'AppData\Roaming'
$local = Join-Path $Folder 'AppData\Local'
New-Item -ItemType Directory -Force -Path $Folder, $roaming, $local | Out-Null
$env:USERPROFILE = $Folder
$env:HOMEDRIVE = Split-Path -Path $Folder -Qualifier
$env:HOMEPATH = Split-Path -Path $Folder -NoQualifier
$env:APPDATA = $roaming
$env:LOCALAPPDATA = $local
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot;$env:SystemRoot\System32\WindowsPowerShell\v1.0;$(Split-Path -Path $Shell);$env:ProgramFiles\Git\cmd"
Get-ChildItem -Path Env: | Where-Object { $_.Name -like 'UV_*' -or $_.Name -in @('CARGO_HOME', 'RUSTUP_HOME', 'VIRTUAL_ENV', 'PYTHONPATH', 'PYTHONHOME') } | Remove-Item
