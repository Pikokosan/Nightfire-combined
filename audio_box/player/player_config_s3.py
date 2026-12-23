# Audio box player pins for an ESP32-S3 DevKitC-1 (N16R8: 16 MB flash, 8 MB
# octal PSRAM), stock MicroPython ESP32_GENERIC_S3 (SPIRAM_OCT variant).
# Installed as player_config.py next to player_main.py:
#   upload_audio_player.ps1 -Port COM3 -Board esp32s3
#
# Pins left alone: 0, 3, 45, 46 (strapping), 19/20 (USB), 43/44 (UART0, the
# USB-serial chip and the REPL), 26-32 (flash), 33-37 (octal PSRAM), 38/48
# (the RGB LED, see LED_PINS).

BOARD = "esp32s3"

# PCM5102A DAC (I2S). Tie the DAC's SCK to GND (it makes its own clock),
# FMT to GND (I2S), FLT and DEMP to GND.
I2S_ID = 0
I2S_BCK_PIN = 4
I2S_WS_PIN = 5            # LRCK / LCK
I2S_DIN_PIN = 6
DAC_XSMT_PIN = 7          # soft mute (low = muted); None if XSMT is tied high

# SD card over SPI (machine.SDCard slot 2 = SPI2 on the S3). These are SPI2's
# own (IO MUX) pins.
SD_SLOT = 2
SD_SCK_PIN = 12
SD_MOSI_PIN = 11
SD_MISO_PIN = 13
SD_CS_PIN = 10

# The board's WS2812, showing the link to the main controller. It is on 48
# or 38 depending on the board revision; nothing else is on either, so both
# are driven. () for no LED.
LED_PINS = (48, 38)

# UART to the audio box's nRF.
UART_ID = 1
UART_BAUD = 115200
UART_TX_PIN = 17          # to the nRF's RX (P0.08)
UART_RX_PIN = 18          # from the nRF's TX (P0.06)
