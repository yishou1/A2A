param([switch]$SkipVcRuntime)
$ErrorActionPreference = 'Stop'
try {
    $scriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path # 使用 PowerShell 2.0 支持的当前脚本路径，兼容 Win7 自带环境。
    $root = Split-Path -Parent $scriptDirectory # tools 的上一级就是部署根目录，不依赖启动时的工作目录。
    $osVersion = [Environment]::OSVersion.Version
    $isX64 = ($env:PROCESSOR_ARCHITECTURE -eq 'AMD64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'AMD64')
    if (-not $isX64 -or $osVersion.Major -lt 6 -or ($osVersion.Major -eq 6 -and $osVersion.Minor -lt 1)) {
        throw 'This package targets Windows 7 SP1 x64 and requires a 64-bit Windows system.'
    }
    if ($osVersion.Major -eq 6 -and $osVersion.Minor -eq 1 -and $osVersion.Build -lt 7601) {
        throw 'Windows 7 Service Pack 1 (build 7601) must be installed first.'
    }
    $python = Join-Path $root 'runtime\python\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        throw 'The package is incomplete: bundled Windows Python is missing.'
    }
    # Win7 的安全 DLL 搜索补丁可由后续累计更新提供，因此检查真实 API 而非仅查补丁号。
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class A2ADllPrerequisite {
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr GetModuleHandle(string name);
    [DllImport("kernel32.dll", CharSet=CharSet.Ansi, ExactSpelling=true)]
    public static extern IntPtr GetProcAddress(IntPtr module, string name);
}
'@
    $kernelModule = [A2ADllPrerequisite]::GetModuleHandle('kernel32.dll')
    if ([A2ADllPrerequisite]::GetProcAddress($kernelModule, 'AddDllDirectory') -eq [IntPtr]::Zero) {
        $update = Join-Path $root 'prerequisites\Windows6.1-KB3063858-x64.msu'
        if (-not (Test-Path -LiteralPath $update)) { throw 'Missing offline KB3063858 package.' }
        $updateProcess = Start-Process -FilePath (Join-Path $env:WINDIR 'System32\wusa.exe') -ArgumentList ('"' + $update + '"'),'/quiet','/norestart' -WindowStyle Hidden -Verb RunAs -Wait -PassThru
        if (@(0, 1641, 3010, 2359302) -notcontains $updateProcess.ExitCode) {
            throw "Windows DLL-search update failed: $($updateProcess.ExitCode). See prerequisites."
        }
        throw 'Windows DLL-search update applied. Restart Windows, then run Install.cmd again.'
    }
    # The redistributable is supplied offline. Run only when Windows does not
    # already provide the required VC++ runtime, and retain reboot status.
    if (-not $SkipVcRuntime -and (-not (Test-Path "$env:WINDIR\System32\msvcp140.dll") -or -not (Test-Path "$env:WINDIR\System32\ucrtbase.dll"))) {
        $installer = Join-Path $root 'prerequisites\vc_redist.x64.exe'
        if (-not (Test-Path $installer)) { throw 'Missing offline VC++ redistributable.' }
        $process = Start-Process -FilePath $installer -ArgumentList '/install','/passive','/norestart' -WindowStyle Hidden -Verb RunAs -Wait -PassThru
        if (@(0, 1638, 3010) -notcontains $process.ExitCode) { throw "VC++ runtime install failed: $($process.ExitCode)" }
        if ($process.ExitCode -eq 3010) { throw 'VC++ runtime installed. Restart Windows, then run Install.cmd again.' }
    }
    & $python -X utf8 -u -B (Join-Path $scriptDirectory 'launcher.py') install # 使用已经解析的 tools 目录定位安装入口。
    if ($LASTEXITCODE -ne 0) { throw "Installation checks failed (exit $LASTEXITCODE)." }
    Write-Host 'Installed. Run Start.cmd. Models and services run locally; no Docker or WSL is required.'
    exit 0
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
