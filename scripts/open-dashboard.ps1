<#
Opens the patient or caregiver page in its own browser window with sound
always allowed, so alerts ring even if nobody has touched the page yet.

Browsers normally block sound until the page is touched once. The
--autoplay-policy=no-user-gesture-required flag lifts that, but only for a
browser started with it, so each page gets its own browser profile (the
patient and caregiver pages also need separate profiles because each browser
remembers which of the two it is).

  powershell -ExecutionPolicy Bypass -File scripts\open-dashboard.ps1 patient
  powershell -ExecutionPolicy Bypass -File scripts\open-dashboard.ps1 caregiver
  powershell -ExecutionPolicy Bypass -File scripts\open-dashboard.ps1 patient -Kiosk
#>
param(
    [ValidateSet("patient", "caregiver")]
    [string]$Page = "patient",
    [string]$Server = "http://localhost:5000",
    [switch]$Kiosk          # full screen, no address bar (a tablet by the bed)
)

$browsers = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
)
$browser = $browsers | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $browser) {
    Write-Error "Chrome or Edge not found. Open $Server/$Page and tap the page once to turn the sound on."
    exit 1
}

$profileDir = Join-Path $env:LOCALAPPDATA "MediAgent\browser-$Page"
New-Item -ItemType Directory -Force $profileDir | Out-Null

$arguments = @(
    "--user-data-dir=`"$profileDir`"",
    "--autoplay-policy=no-user-gesture-required",
    "--no-first-run",
    "--no-default-browser-check"
)
if ($Kiosk) { $arguments += @("--kiosk", "$Server/$Page") }
else { $arguments += "--app=$Server/$Page" }

Start-Process -FilePath $browser -ArgumentList $arguments
