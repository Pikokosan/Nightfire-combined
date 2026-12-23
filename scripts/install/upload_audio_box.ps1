# Installs the audio box firmware (audio_box/) on a nice!nano over USB:
# audio_box/main/ and the shared radio code from main/, as one file.
# The board needs the Nightfire MicroPython image (firmware/nrf52840/).
param(
    [string]$Port = "COM7",
    [int]$Baud = 115200,
    [string]$ConfigPath = "",
    [switch]$NoMpy
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$Python = "C:\Users\hog28\.micropython-studio\.venv\Scripts\python.exe"
$Uploader = Join-Path $Root "scripts\lib\raw_micropython_upload.py"
$MpyCross = "mpy-cross"

if (-not (Test-Path -LiteralPath $Python)) {
    $Python = "py"
}

$MpyCrossCommand = Get-Command $MpyCross -ErrorAction SilentlyContinue
if ($MpyCrossCommand) {
    $MpyCross = $MpyCrossCommand.Source
}
elseif (-not $NoMpy) {
    throw "mpy-cross was not found. Install mpy-cross or rerun with -NoMpy."
}

$BuildDir = Join-Path $Root "build\audio_box_upload"
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

# The box runs one file: audio_main with the player link and the shared radio
# code in it, so an update over the air replaces it whole.
$Bundle = Join-Path $BuildDir "audio_main.py"
& $Python (Join-Path $Root "scripts\build\build_field_mpy_bundle.py") --main-dir (Join-Path $Root "main") --audio-dir (Join-Path $Root "audio_box\main") --output $Bundle
if ($LASTEXITCODE -ne 0) {
    throw "Failed to build the audio box firmware file."
}

# Remove both forms of every file (the separate ones used before 0.2.7 and
# other firmware's leftovers), so an old .py never shadows a new .mpy.
$OldFiles = @("audio_main", "player_link", "nfcp", "module_ota", "nrf_module_common", "mesh", "module_link",
    "module_script", "module_lcd", "lcd1602_i2c", "nrf_dummy_main", "field_main")
$UploadArgs = @($Uploader, "--port", $Port, "--baud", "$Baud", "--delete", "main.py")
foreach ($name in $OldFiles) {
    $UploadArgs += @("--delete", "$name.py", "--delete", "$name.mpy")
}

if ($ConfigPath) {
    $UploadArgs += @("--delete", "nrf_node_config.py")
}

# main.py only imports audio_main and calls its main().
$UploadArgs += @(".\audio_box\main\audio_boot.py:main.py")
if ($NoMpy) {
    $UploadArgs += @("$($Bundle):audio_main.py")
}
else {
    $Mpy = Join-Path $BuildDir "audio_main.mpy"
    & $MpyCross -O3 -o $Mpy $Bundle
    if ($LASTEXITCODE -ne 0) {
        throw "mpy-cross failed for $Bundle"
    }
    $UploadArgs += @("$($Mpy):audio_main.mpy")
}

if ($ConfigPath) {
    $UploadArgs += @("$($ConfigPath):nrf_node_config.py")
}

Push-Location $Root
try {
    & $Python @UploadArgs

    if ($LASTEXITCODE -ne 0) {
        throw "Audio box upload failed with exit code $LASTEXITCODE."
    }

    Write-Host "Done. The audio box firmware is installed on $Port."
}
finally {
    Pop-Location
}
