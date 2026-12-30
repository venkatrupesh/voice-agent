param(
    [switch]$AutoStart
)

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Target = Join-Path $ProjectRoot "scripts\start_jarvis.bat"
$WshShell = New-Object -ComObject WScript.Shell

$DesktopPath = Join-Path $env:USERPROFILE "OneDrive\Desktop"
if (-not (Test-Path $DesktopPath)) {
    $DesktopPath = [Environment]::GetFolderPath("Desktop")
}

$DesktopShortcut = $WshShell.CreateShortcut((Join-Path $DesktopPath "Jarvis.lnk"))
$DesktopShortcut.TargetPath = $Target
$DesktopShortcut.WorkingDirectory = $ProjectRoot
$DesktopShortcut.Description = "Launch Jarvis Voice Agent"
$DesktopShortcut.Save()
Write-Host "Created Desktop shortcut: $(Join-Path $DesktopPath 'Jarvis.lnk')"

if ($AutoStart) {
    $StartupPath = [Environment]::GetFolderPath("Startup")
    $StartupShortcut = $WshShell.CreateShortcut((Join-Path $StartupPath "Jarvis.lnk"))
    $StartupShortcut.TargetPath = $Target
    $StartupShortcut.WorkingDirectory = $ProjectRoot
    $StartupShortcut.Description = "Auto-start Jarvis Voice Agent on login"
    $StartupShortcut.Save()
    Write-Host "Created Startup shortcut: $(Join-Path $StartupPath 'Jarvis.lnk')"
}
