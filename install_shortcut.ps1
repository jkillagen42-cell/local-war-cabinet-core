# Creates Start Menu and desktop shortcuts for Local War Cabinet.
# Run once:  powershell.exe -NoProfile -ExecutionPolicy Bypass -File install_shortcut.ps1
$ErrorActionPreference = "Stop"

$project = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $project "run_lwc.pyw"

$python = $null
foreach ($candidate in @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\pythonw.exe",
        "C:\Python312\pythonw.exe")) {
    if (Test-Path $candidate) { $python = $candidate; break }
}
if (-not $python) {
    $found = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($found) { $python = $found.Source }
}
if (-not $python) {
    throw "pythonw.exe was not found. Install Python 3.12 or edit this script."
}
if (-not (Test-Path $target)) {
    throw "run_lwc.pyw was not found next to this script."
}

$shell = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs\Local War Cabinet.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "Local War Cabinet.lnk")
)

foreach ($shortcutPath in $targets) {
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $python
    $shortcut.Arguments = "`"$target`""
    $shortcut.WorkingDirectory = $project
    $shortcut.Description = "Local War Cabinet - advisory only strategic advisor"
    $shortcut.IconLocation = "$python,0"
    $shortcut.Save()
    Write-Host "Created $shortcutPath"
}
Write-Host "Done. Start the app from the Start Menu."
