# Set up Lago Agents on Windows, natively (no WSL). From this folder, in PowerShell:
#   powershell -ExecutionPolicy Bypass -File install.ps1
# Checks what it needs and puts Lago Agents in the Start menu. Nothing is downloaded.
param([string]$ShortcutFolder = [Environment]::GetFolderPath("Programs"))
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$missing = @()

# Python 3.11 or newer. The "python" Windows comes with only opens the Store, so ask the launcher first.
$python = $null
foreach ($candidate in @(@("py", "-3"), @("python"))) {
    if (-not (Get-Command $candidate[0] -ErrorAction SilentlyContinue)) { continue }
    $rest = @($candidate | Select-Object -Skip 1) + @("-c", "import sys; sys.version_info >= (3, 11) and print(sys.executable)")
    try { $found = & $candidate[0] @rest } catch { $found = $null }
    if ($found -and (Test-Path $found)) { $python = $found; break }
}
if (-not $python) { $missing += "Python 3.11 or newer: winget install Python.Python.3.13" }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { $missing += "Git for Windows, with Git Bash: winget install Git.Git" }
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) { $missing += "Claude Code: irm https://claude.ai/install.ps1 | iex   (then run claude once to log in)" }
if (-not ($env:LAGO_TMUX -or (Get-Command psmux -ErrorAction SilentlyContinue) -or (Get-Command tmux -ErrorAction SilentlyContinue))) {
    $missing += "psmux, which keeps agents running: winget install marlocarlo.psmux"
}
if ($missing) {
    Write-Host "Lago Agents needs these first (then open a new PowerShell and run this again):"
    $missing | ForEach-Object { Write-Host "  - $_" }
    exit 1
}

$pythonw = Join-Path (Split-Path -Parent $python) "pythonw.exe"
New-Item -ItemType Directory -Force $ShortcutFolder | Out-Null
$path = Join-Path $ShortcutFolder "Lago Agents.lnk"
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '"' + (Join-Path $here "lago-agents.pyw") + '"'
$shortcut.WorkingDirectory = $HOME
$shortcut.Description = "A control hub for teams of AI agents"
$icon = Join-Path $here "lago\ui\lago-agents.ico"
if (Test-Path $icon) { $shortcut.IconLocation = $icon }
$shortcut.Save()
Write-Host "Lago Agents is in the Start menu: $path"
Write-Host "No background services on Windows yet: the scheduler runs while the app is open."
