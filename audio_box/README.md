# Audio box

A mesh node that plays a show's soundtrack and broadcasts the show position
(SHOW_TIME), so armed field modules fire their cues in time with the music.
The position comes from the player, which counts the samples it sends to
the DAC; the box follows it. (The plan was SMPTE LTC on the track's right
channel, decoded from the DAC's output; dropped for now, 2026-12-17.)

The design, protocol and build order are in [design.md](design.md).
Where the work stands, the bench, and the parts to order before going on:
[STATUS.md](STATUS.md).

## Status

- Step 1 (field modules follow SHOW_TIME) and step 2 (bridge and app can
  start and run a show that follows the box) are done.
- Step 3: the box firmware runs on a fake clock (audio-box 0.1.0). It runs
  on the old LCD dummy (COM18) and passed the bench check with the bridge
  (`scripts/bench/test_audio_box_bench.py`, 19 of 19). Still to do: modules
  following it on the bench, and the radio A/B.
- Step 4 (a real player): the player is an ESP32 (or ESP32-S3) with a
  PCM5102A DAC. The LTC reference encoder, decoder and test-track
  generator, the player firmware and the box's player driver (audio-box
  0.2.7, `PLAYER = "uart"`) are done. The player (audio-player 0.3.3) runs
  on an ESP32-S3 and plays through its I2S, driven by the box over the
  UART; the bench check passes from the bridge through to it (19 of 19).
  The DAC is wired and works, checked by ear (2026-12-16), and so does
  the SD card (2026-12-17). LTC is dropped for now (2026-12-17):
  next is measuring the output delay (bench test 4).

## Layout

| Path | Contents |
|---|---|
| `design.md` | Design: protocol, module and app behaviour, hardware, build order |
| `STATUS.md` | Where we are, the bench boards, parts to order |
| `main/audio_main.py` | Box firmware (fake clock until step 4) |
| `main/audio_boot.py` | Installed as `main.py`: loads `audio_main` |
| `configs/audio_box.py` | Default config, installed as `nrf_node_config.py` |
| `main/player_link.py` | The box's driver for the ESP32 player (UART) |
| `main/ltc.py` | LTC encoder and decoder (reference for the nRF's native decoder) |
| `tools/make_ltc_track.py` | Makes test tracks: LTC on the right, clicks on the left |
| `player/player_main.py` | ESP32 player firmware: WAV from SD card to the PCM5102A, UART commands |
| `player/player_config.py` | Player pins for an ESP32 DevKit, installed as `player_config.py` |
| `player/player_config_s3.py` | Player pins for an ESP32-S3 DevKitC-1 (`-Board esp32s3`) |
| `player/player_boot.py` | Installed on the ESP32 as `main.py` |
| `player/soak_test.py` | Soak test on the board: a long track from flash, dropouts and clock rate |

Code the box shares with the other devices (`nfcp.py`, `mesh.py`,
`module_link.py`, `module_ota.py`, `nrf_module_common.py`) stays in
`../main/`. The tests are `../scripts/tests/test_audio_box.py`.

## Installing

The board needs the Nightfire MicroPython image (`firmware/nrf52840/`).
Then, from the repository root (or the VS Code task "Audio box: upload"):

    powershell -ExecutionPolicy Bypass -File scripts\install\upload_audio_box.ps1 -Port COM7 -ConfigPath audio_box\configs\audio_box.py

That installs one file, `audio_main.mpy`, with the player link and the shared
radio code packed into it, plus `main.py` and the config. After that the box
can be updated over the radio from the app's Firmware page.

To pair it with the bridge like a module, set `PAIR_BUTTON_PIN` in the
config to a pin with a button to ground and hold the button at power-up.

## The player (ESP32 or ESP32-S3 + PCM5102A)

The player runs on an ESP32 DevKit or an ESP32-S3 DevKitC-1; only the pins
differ (`player/player_config.py`, `player/player_config_s3.py`).

Wiring (ESP32 DevKit pins, `player/player_config.py`):

| ESP32 | To |
|---|---|
| GPIO26 | PCM5102A BCK |
| GPIO25 | PCM5102A LCK (LRCK) |
| GPIO22 | PCM5102A DIN |
| GPIO21 | PCM5102A XSMT (soft mute; or tie XSMT high and set `DAC_XSMT_PIN = None`) |
| GND | PCM5102A SCK, FMT, FLT, DEMP, GND |
| 3V3 | PCM5102A VIN, SD card VCC |
| GPIO18 / 23 / 19 / 5 | SD card SCK / MOSI / MISO / CS |
| GPIO17 (TX) / GPIO16 (RX) | the nice!nano's P0.08 (RX) / P0.06 (TX), and a common GND |

Wiring on an ESP32-S3 DevKitC-1 (`player/player_config_s3.py`). It keeps off
the strapping pins, USB (19/20), UART0 (43/44, the REPL), the flash
(26-32), the octal PSRAM (33-37) and the RGB LED (38/48):

| ESP32-S3 | To |
|---|---|
| GPIO4 | PCM5102A BCK |
| GPIO5 | PCM5102A LCK (LRCK) |
| GPIO6 | PCM5102A DIN |
| GPIO7 | PCM5102A XSMT |
| GND | PCM5102A SCK, FMT, FLT, DEMP, GND |
| 3V3 | PCM5102A VIN, SD card VCC |
| GPIO12 / 11 / 13 / 10 | SD card SCK / MOSI / MISO / CS |

The SD card goes on 3V3. Many microSD modules are made for 5 V, with a
3.3 V regulator (AMS1117 type): on 3V3 that leaves the card too little to
start (`send_op_cond ... 0x107` at boot). Bypass the regulator (solder its
input to its output) or use a module with none. The S3 DevKitC-1's 5V pin
is an input and can't power the module. Not every card works over SPI;
try another if one starts but reads fail.
| GPIO17 (TX) / GPIO18 (RX) | the nice!nano's P0.08 (RX) / P0.06 (TX), and a common GND |

The S3 needs MicroPython's `ESP32_GENERIC_S3` image; an N8R8 or N16R8 board
(octal PSRAM) needs its `SPIRAM_OCT` variant. Both 44.1 and 48 kHz play
at the right rate (within 2 ppm over 60 s), and the box follows the
player's clock anyway (audio-box 0.2.1+).

The PCM5102A's output goes to the amplifier, both channels now that LTC
is dropped for now. If LTC comes back, the right output carries it to the
nRF's P0.02, AC coupled and biased: see "LTC input circuit" in
[design.md](design.md) (not built).

On the box, set `PLAYER = "uart"` in its config (`configs/audio_box.py`)
and reinstall it. Install the player (stock MicroPython on the ESP32
first), then copy the tracks to the SD card (any `.wav` name; restart the player after
adding files):

    powershell -ExecutionPolicy Bypass -File scripts\install\upload_audio_player.ps1 -Port COM7
    powershell -ExecutionPolicy Bypass -File scripts\install\upload_audio_player.ps1 -Port COM3 -Board esp32s3

While it plays, the box asks for its status every 500 ms; if the player
hears nothing from the box for 2 s (a pulled wire, a hung box) it stops
the track on its own.

The S3 board's RGB LED shows the link to the main controller (`LED_PINS`
in its config; the plain ESP32 has none):

| LED | Meaning |
|---|---|
| Green, steady | The box hears the controller (the bridge, with the app connected) |
| Red, blinking | The box runs but hasn't heard the controller for 8 s. Also normal for up to 20 s after a STOP or SAFE while armed: the bridge goes quiet so modules disarm |
| Blue, steady | The player has heard nothing from the box for 5 s (UART wire, box off, its radio failed, or box firmware before 0.2.6) |

At boot it prints its version, the board and the tracks it found. With
no SD card it plays tracks from a `/tracks` folder on its flash if there
is one (for bench tests; `soak_test.py`'s `make_track` can write one),
otherwise it runs with no tracks. A card put in or swapped later is
found within about a second, with no restart, while nothing plays
(player 0.3.3); one pulled out during a track stops the music. To check the hardware, stop it
at the REPL (Ctrl-C) and run `import player_main; player_main.selftest()`:
SD card, UART, and I2S at 48 and 44.1 kHz with a 1 kHz tone on both
channels, timing the writes for a rough check of the sample rate.

`player/soak_test.py` is the longer check, which needs no DAC or SD card:
it writes a 60 s track to the board's flash and plays it three times,
measuring the gaps between I2S writes (dropouts), the position's rate
against the board's clock, and free memory (about 7 minutes at 48 kHz,
most of it writing the track; `soak_test.clean()` deletes it). With an
SD card, `soak_test.run(root="/sd/soak", seconds=300, plays=1)` plays
from the card instead (stop the player first: it holds the card):

    mpremote connect COM3 run audio_box/player/soak_test.py

## Making a test track

    py -3 audio_box/tools/make_ltc_track.py 007.wav --seconds 60 --cues 500,1500,3000

## Tests

From the repository root:

    py -3 scripts/tests/test_audio_box.py
    py -3 scripts/tests/test_ltc.py
    py -3 scripts/tests/test_audio_player.py
    py -3 scripts/tests/test_player_link.py
