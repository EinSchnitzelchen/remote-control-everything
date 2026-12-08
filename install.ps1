# Makes the rce skill of this checkout available to Claude Code on Windows.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# Links <checkout>\rce to %USERPROFILE%\.claude\skills\rce (a junction: no admin rights needed,
# and `git pull` in the checkout updates the skill), then runs the environment check, which
# creates the skill's private virtualenv on first use.
$ErrorActionPreference = "Stop"
$skill = Join-Path $PSScriptRoot "rce"
$skillsDir = Join-Path $env:USERPROFILE ".claude\skills"

if (-not (Test-Path (Join-Path $skill "SKILL.md"))) { throw "no rce\SKILL.md next to this script" }
New-Item -ItemType Directory -Force $skillsDir | Out-Null
# two skills: /rce (every day) and /rce-full (the exact picture from the start)
foreach ($name in @("rce", "rce-full")) {
    $source = Join-Path $PSScriptRoot $name
    $target = Join-Path $skillsDir $name
    if (Test-Path $target) {
        Write-Host "A skill named $name is already installed at $target - leaving it as it is."
    } else {
        New-Item -ItemType Junction -Path $target -Target $source | Out-Null
        Write-Host "Linked $target -> $source"
    }
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "Python was not found. Install Python 3.11 - 3.13 from python.org (tick 'Add to PATH'), then run this script again."
    exit 1
}
& python (Join-Path $skill "scripts\rce.py") doctor
Write-Host ""
Write-Host "Done. Start Claude Code and type /rce   (the first call builds the exact picture of your network; /rce-full repeats that later)"
