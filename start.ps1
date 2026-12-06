#Requires -Version 7
[CmdletBinding()]
param(
    [ValidateRange(0, 65535)]
    [int]$Port = 8767,
    [string]$State,
    [string]$Python,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$runtime = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\work'))
if (-not (Test-Path -LiteralPath $runtime -PathType Container)) {
    $runtime = Join-Path $PSScriptRoot '.runtime'
}
if (-not $State) {
    $State = Join-Path $runtime 'auction-lab-session.json'
}
if (-not $Python) {
    $Python = Join-Path $runtime 'auction-env\Scripts\python.exe'
}

Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "Python executable not found: $Python. See README.md for setup or pass -Python."
    }
    $Python = (Resolve-Path -LiteralPath $Python).ProviderPath
    $serverArgs = @('-B', '-m', 'auction.server', '--port', $Port, '--state', $State, '--reuse')
    if ($NoBrowser) {
        $serverArgs += '--no-browser'
    }
    & $Python @serverArgs
    $serverExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $serverExitCode
