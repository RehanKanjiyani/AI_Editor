<#
.SYNOPSIS
  Reproducible Windows setup for AI-Video-Editor: venv, dependencies, desktop-control backend,
  Claude Code config, and a diagnostic run.

.DESCRIPTION
  Run from anywhere:   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
  Options:
    -PythonExe  <path|command>   Python 3.10+ used to create the venv (default: python; try "py" with -PythonArgs "-3.12")
    -PythonArgs <args>           Extra args for -PythonExe, e.g. "-3.12" when using the py launcher
    -SkipDesktop                 Do not install the computer-use backend (requirements-desktop.txt), do not register it in
                                 the generated configs, and run no desktop diagnostics. This is NOT an error: everything
                                 else (core deps, media-tools, workflow-tools, analysis, ffprobe check) is still set up
                                 and checked. CapCut cannot be operated until you re-run without -SkipDesktop.
    -SkipConfig                  Do not generate .mcp.json / link the skill
    -OpenCode                    Also generate opencode.json (current V2 schema) in addition to Claude Code's .mcp.json

  STATUS: written carefully but NOT executed on Windows by its author (none was available). Every step
  prints what it does and stops on the first error; run the steps manually from docs\SETUP_WINDOWS.md if one fails.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "python",
    [string]$PythonArgs = "",
    [switch]$SkipDesktop,
    [switch]$SkipConfig,
    [switch]$OpenCode
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }
function Run-Native {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "'$Exe $($Arguments -join ' ')' exited with code $LASTEXITCODE" }
}

Step "Checking Python (3.10 or newer required)"
$pyArgs = @(); if ($PythonArgs) { $pyArgs = $PythonArgs.Split(" ", [StringSplitOptions]::RemoveEmptyEntries) }
Run-Native $PythonExe ($pyArgs + @("-c", "import sys; print(sys.version); sys.exit(0 if sys.version_info >= (3,10) else 1)"))

$venv = Join-Path $Root ".venv"
$venvPy = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Step "Creating virtual environment at $venv"
    Run-Native $PythonExe ($pyArgs + @("-m", "venv", $venv))
} else {
    Step "Reusing virtual environment at $venv"
}

Step "Installing core dependencies"
Run-Native $venvPy @("-m", "pip", "install", "--upgrade", "pip")
Run-Native $venvPy @("-m", "pip", "install", "-r", (Join-Path $Root "requirements.txt"))

if (-not $SkipDesktop) {
    Step "Installing the desktop-control backend (pinned commit; needs git on PATH)"
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "git is required to install the pinned backend. Install Git for Windows or rerun with -SkipDesktop." }
    Run-Native $venvPy @("-m", "pip", "install", "-r", (Join-Path $Root "requirements-desktop.txt"))
}

if (-not (Test-Path (Join-Path $Root ".env"))) {
    Step "Creating .env from .env.example (all values optional)"
    Copy-Item (Join-Path $Root ".env.example") (Join-Path $Root ".env")
}

if (-not $SkipConfig) {
    Step "Generating Claude Code config (.mcp.json) and linking the CapCut skill"
    $agentArgs = @((Join-Path $Root "adapters\setup_agents.py"), "--python", $venvPy)
    if ($SkipDesktop) { $agentArgs += "--no-computer-use" }
    Run-Native $venvPy ($agentArgs + @("--target", "claude"))
    if ($OpenCode) {
        Step "Generating OpenCode config (opencode.json, V2 schema)"
        Run-Native $venvPy ($agentArgs + @("--target", "opencode"))
    }
}

if (-not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
    Write-Host ""
    Write-Host "WARNING: ffprobe not found on PATH. Install FFmpeg and add it to PATH (or set FFPROBE_PATH / FFMPEG_PATH in .env)." -ForegroundColor Yellow
    Write-Host "         Without it, exported videos cannot be verified and the project cannot reach 10_completed." -ForegroundColor Yellow
}

if ($SkipDesktop) {
    Step "Running the diagnostic WITHOUT desktop checks (-SkipDesktop)"
    & $venvPy -m adapters.diagnose --skip-desktop
} else {
    Step "Running the diagnostic (start CapCut first for the live desktop checks)"
    & $venvPy -m adapters.diagnose
}
$diagExit = $LASTEXITCODE
Write-Host ""
if ($diagExit -ne 0) { Write-Host "Diagnostic reported failures; see the [FAIL] lines above." -ForegroundColor Yellow } else { Write-Host "Diagnostic finished without FAIL checks." -ForegroundColor Green }
if ($SkipDesktop) { Write-Host "Desktop backend was skipped by request; re-run without -SkipDesktop to install and check it." }
else { Write-Host "Read the last line: desktop control is only VERIFIED if the live checks passed on this machine." }
Write-Host "Next: docs\SETUP_WINDOWS.md, section 'Acceptance test in CapCut'."
exit $diagExit
