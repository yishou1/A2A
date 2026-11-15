[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Ollama,
    [Parameter(Mandatory=$true)][string]$Output,
    [string]$Cache
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
try {
    foreach ($tool in @('git','cmake','ninja','npm')) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Online builder is missing: $tool" }
    }
    & $Python -c 'import sys; assert sys.version_info[:2] == (3,11), "Use Python 3.11 x64 on the build machine"; import yaml,huggingface_hub,tiktoken'
    if ($LASTEXITCODE -ne 0) { throw 'Builder Python/dependencies are missing. See docs/windows-native-offline.md.' }
    if (Test-Path -LiteralPath $Output) { throw "Choose a fresh output directory: $Output" }
    if (-not $Cache) { $Cache = Join-Path $repo '.windows-build' }
    New-Item -ItemType Directory -Force -Path $Cache | Out-Null
    $modelStore = Join-Path $Cache 'ollama-models'
    & $Python (Join-Path $PSScriptRoot 'prefetch_models.py') --ollama $Ollama --models-dir $modelStore
    if ($LASTEXITCODE -ne 0) { throw 'Build-time model prefetch failed.' }
    & $Python (Join-Path $PSScriptRoot 'build_bundle.py') build --output $Output --cache $Cache `
        --ollama-runtime (Split-Path -Parent $Ollama) --ollama-models $modelStore
    if ($LASTEXITCODE -ne 0) { throw 'Bundle assembly failed. Preserve the build cache and inspect the error.' }
    Write-Host "Assembled candidate: $Output"
    Write-Host 'Validate a separate copy on clean disconnected Windows before customer acceptance.'
    exit 0
}
catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
