param([switch]$SkipVcRuntime)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
try {
    if ([Environment]::OSVersion.Version.Major -lt 10 -or -not [Environment]::Is64BitOperatingSystem) {
        throw 'This release requires Windows 10/11 x64. Windows 7 is not supported.'
    }
    $python = Join-Path $root 'runtime\python\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        throw 'The package is incomplete: bundled Windows Python is missing.'
    }
    # The redistributable is supplied offline. Run only when Windows does not
    # already provide the required VC++ runtime, and retain reboot status.
    if (-not $SkipVcRuntime -and -not (Test-Path "$env:WINDIR\System32\msvcp140.dll")) {
        $installer = Join-Path $root 'prerequisites\vc_redist.x64.exe'
        if (-not (Test-Path $installer)) { throw 'Missing offline VC++ redistributable.' }
        $process = Start-Process -FilePath $installer -ArgumentList '/install','/passive','/norestart' -Verb RunAs -Wait -PassThru
        if (@(0, 1638, 3010) -notcontains $process.ExitCode) { throw "VC++ runtime install failed: $($process.ExitCode)" }
        if ($process.ExitCode -eq 3010) { throw 'VC++ runtime installed. Restart Windows, then run Install.cmd again.' }
    }
    & $python -X utf8 -u -B (Join-Path $PSScriptRoot 'launcher.py') install
    if ($LASTEXITCODE -ne 0) { throw "Installation checks failed (exit $LASTEXITCODE)." }
    Write-Host 'Installed. Run Start.cmd. No Docker or WSL is required.'
    exit 0
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
