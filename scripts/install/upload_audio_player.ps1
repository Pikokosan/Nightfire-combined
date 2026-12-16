# Installs the audio box player (audio_box/player/) on an ESP32 running stock
# MicroPython: player_main.py, its pin config and a main.py that starts it.
# Tracks go on the player's SD card by hand (any .wav name, 16-bit stereo).
# -Board esp32 (ESP32 DevKit) or esp32s3 (ESP32-S3 DevKitC-1) picks the pin
# config; -ConfigPath overrides it.
param(
    [string]$Port = "COM7",
    [ValidateSet("esp32", "esp32s3")]
    [string]$Board = "esp32",
    [string]$ConfigPath = ""
)

if (-not $ConfigPath) {
    if ($Board -eq "esp32s3") {
        $ConfigPath = ".\audio_box\player\player_config_s3.py"
    }
    else {
        $ConfigPath = ".\audio_box\player\player_config.py"
    }
}

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$Python = "C:\Users\hog28\.micropython-studio\.venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    $Python = "py"
}

Push-Location $Root
try {
    & $Python ".\scripts\lib\raw_micropython_upload.py" `
        --port $Port `
        --delete "main.py" `
        ".\audio_box\player\player_main.py:player_main.py" `
        "$($ConfigPath):player_config.py" `
        ".\audio_box\player\player_boot.py:main.py"

    if ($LASTEXITCODE -ne 0) {
        throw "Audio player upload failed with exit code $LASTEXITCODE."
    }

    Write-Host "Done. The audio player ($ConfigPath) is installed on $Port."
}
finally {
    Pop-Location
}
