$ErrorActionPreference = 'Stop'
$paths = @(
    (Join-Path $PSScriptRoot '.venv\Scripts\python.exe'),
    (Join-Path $HOME '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe')
)
$python = $paths | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $python) { $python = (Get-Command python -ErrorAction Stop).Source }
Push-Location -LiteralPath $PSScriptRoot
try {
    & $python -X utf8 -m rvperf @args
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result
