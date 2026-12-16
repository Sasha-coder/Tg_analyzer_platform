# Restart only the local browser version of this checkout.
$ErrorActionPreference = 'Stop'
$python = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'venv\Scripts\python.exe')).Path
$listeners = @(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 8550 |
    Select-Object -ExpandProperty OwningProcess -Unique)

if ($listeners.Count) {
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($listeners[0])"
    $command = '^"?' + [regex]::Escape($python) + '"?\s+(?:-u\s+)?app\.py\s*$'
    if ($listeners.Count -ne 1 -or $owner.CommandLine -notmatch $command) {
        throw 'Port 8550 is in use by another application or launch mode. Nothing was stopped.'
    }
    $process = Get-Process -Id $owner.ProcessId
    # CIM truncates the Windows creation timestamp to microseconds (10 ticks).
    if ([Math]::Abs(($process.StartTime - $owner.CreationDate).Ticks) -ge 10) {
        throw 'The listener changed. Please retry.'
    }
    Stop-Process -InputObject $process
    if (-not $process.WaitForExit(10000)) {
        throw 'TG Radar did not stop within 10 seconds.'
    }
}

$oldHost = $env:FLET_SERVER_IP
$oldPort = $env:FLET_SERVER_PORT
Push-Location -LiteralPath $PSScriptRoot
try {
    $env:FLET_SERVER_IP = '127.0.0.1'
    $env:FLET_SERVER_PORT = '8550'
    & $python -u app.py
} finally {
    Pop-Location
    $env:FLET_SERVER_IP = $oldHost
    $env:FLET_SERVER_PORT = $oldPort
}
