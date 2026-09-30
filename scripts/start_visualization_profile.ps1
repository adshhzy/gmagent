param(
  [Parameter(Mandatory=$true)][string]$Manifest,
  [Parameter(Mandatory=$true)][string]$Profile
)
$ErrorActionPreference = 'Stop'
$config = Get-Content -LiteralPath (Resolve-Path -LiteralPath $Manifest) -Raw | ConvertFrom-Json
$selected = $config.profiles.PSObject.Properties[$Profile].Value
if (!$selected -or $selected.readOnly -ne $true) { throw 'Choose an explicitly read-only profile.' }
$rootPath = (Resolve-Path -LiteralPath $selected.codeRoot).Path
$dbPath = (Resolve-Path -LiteralPath $selected.database).Path
$pythonPath = Join-Path $rootPath '.venv\Scripts\python.exe'
$checker = Join-Path $rootPath 'scripts\check_visualization_readiness.py'
if (Get-NetTCPConnection -State Listen -LocalPort $selected.port -ErrorAction SilentlyContinue) {
  & $pythonPath $checker --manifest $Manifest --profile $Profile
  if ($LASTEXITCODE -ne 0) { throw 'Port is occupied by an unverified or outdated service. No process was stopped.' }
  return
}
$logRoot = Join-Path $rootPath '.codex_tmp'
if (!(Test-Path -LiteralPath $logRoot)) { New-Item -ItemType Directory -Path $logRoot | Out-Null }
$stamp = [guid]::NewGuid().ToString('N')
$arguments = @(
  ('"' + (Join-Path $rootPath 'scripts\run_visualization.py') + '"'),
  '--code-root', ('"' + $rootPath + '"'), '--db-path', ('"' + $dbPath + '"'),
  '--port', [string]$selected.port, '--read-only', '--expected-source-id', $selected.expectedSourceId
)
Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory $rootPath -WindowStyle Hidden -PassThru `
  -RedirectStandardOutput (Join-Path $logRoot "visualization-$stamp.out.log") `
  -RedirectStandardError (Join-Path $logRoot "visualization-$stamp.err.log") | Select-Object Id
for ($attempt = 0; $attempt -lt 15; $attempt++) {
  Start-Sleep -Seconds 1
  & $pythonPath $checker --manifest $Manifest --profile $Profile
  if ($LASTEXITCODE -eq 0) { return }
}
throw 'Service did not pass readiness checks. Inspect the new log files; no fallback database was selected.'
