# Audio box: where we are, and parts to order

Written 2026-11-24. The design and the build order are in
[design.md](design.md); this page is the short version, the bench as it is
now, and what has to be bought before the work can go on.

## Where we are

| Step | What | State |
|---|---|---|
| 1 | Modules follow the box's SHOW_TIME (chase mode) | Done, committed (`2cac449`). Field 0.3.3+, dummy 0.2.3+ |
| 2 | Bridge and app start and run a chase show | Done, committed (`67aa272`). Bridge usb-master-0.4.7 on COM12. No app screen yet |
| 3 | Box firmware on a fake clock, bench-tested | Done, committed (`57948bc`). Box on COM18, one module (COM16) followed it in 10 shows within ~2 ms by its own clock |
| 4 | A real player (LTC dropped for now, 2026-12-17) | Player, DAC and SD card working; output delay not measured yet (see below) |
| 5 | App screens: track picker, box status, audio delay, jump and loss counts | Not started |

**Step 4, done (tested on the PC only, committed in `e2a71bd`):**
- `main/ltc.py`: LTC encoder and decoder (the reference for the nRF's C
  decoder). Sync times within 0.3 µs on generated audio.
- `tools/make_ltc_track.py`: test tracks, LTC on the right, a click on the
  left at each cue.
- `player/`: ESP32 + PCM5102A player firmware (audio-player 0.1.0): WAV
  from an SD card, UART commands from the box.
- `main/player_link.py`: the box's driver for that player (audio-box
  0.2.0, `PLAYER = "uart"`), with fail-stop checks.
- Tests: `test_ltc.py`, `test_audio_player.py`, `test_player_link.py`;
  all 24 Python test files pass.

**Step 4, first on hardware (2026-11-27):** the player (audio-player
0.2.4) runs on an ESP32-S3 DevKitC-1 N16R8 on COM3, stock MicroPython
1.29.0, then with no DAC or SD card. `selftest()` passes. The soak test
(`player/soak_test.py`, 2026-11-28): a 60 s track from flash played 3
times at 48 kHz and 3 at 44.1 kHz, no dropouts (longest gap between I2S
writes 15.7 / 16.7 ms against an 85 / 93 ms buffer), the position's rate
within 2 ppm of the board's clock at both rates and at most 3.7 ms off
that line, every play ending on time with `ENDED`, free memory steady
(7.9 MB lowest). Reads from an SD card will add to the gaps; check them
again with the card.
A 3 s track from the board's flash played through the real I2S: the UART
commands answer right, the position runs at the wall clock's rate, the
track ends on time with `ENDED`. The reported position is a steady 64 ms
behind what the write timing implies; whether that is the real output
delay can only be measured with the DAC and a scope (bench test 4).

**Box to player over the UART (2026-12-01):** the S3's GPIO17/18 wired
to COM18's P0.08/P0.06 and GND. The box (audio-box 0.2.2, `PLAYER =
"uart"`) drove the player through `player_link.UartPlayer` from its REPL,
with a 30 s track on the S3's flash: PING, LOAD (and a missing track),
STATUS round trip 5-9 ms, PLAY, the track ending on time (30,084 ms) by
the player's STATUS, PLAY from 20 s, STOP. The box follows the player
within 9 ms once settled. It starts about 85 ms ahead (the player counts
only what has left its DMA buffer) and takes about 5 s to settle: which
of the two is the real output is bench test 4 again. Found and fixed
(box 0.2.2, player 0.2.1): the box's TX glitches as it resets, the junk
spoiled the player's next command, so the box's first LOAD after a reset
failed (3 of 3); and junk that isn't UTF-8 coming back would have thrown
in the box's loop and stopped the show. Every line now goes out with a
newline before it too, and the box drops lines it can't decode; 5 of 5
resets then fine.

**Bridge to player (2026-12-01):** `test_audio_box_bench.py --port COM12
--box-port COM18 --track 7 --track-ms 40000`, 19 of 19: the bridge (COM12)
over the radio to the box (COM18), over the UART to the player (COM3)
playing a 40 s track from its flash (`/tracks/007.wav`; with no SD card
the player uses `/tracks`, audio-player 0.2.2). LOAD, a bad track
refused, PLAY, status within 242 ms of the PC clock (status round trips
included), SHOW_TIME on air (11.4 frames/s more than idle), the end,
STOP, quiet after. Its "box clock vs PC" line read -13,079 ppm: that
is over the first 10 s, while the box settles from 85 ms ahead of the
player (8,500 ppm of it) plus round-trip noise, not a clock error.

**Faults mid-play (2026-12-01),** playing track 7 from the bridge, a
fault 4.7 s in, the box's status read every 0.25 s:
- the player's loop stalls (Ctrl-C at its REPL): the box stops after
  1.5-1.6 s ("player fault: not answering"), SHOW_TIME says stopped,
  then goes quiet; LOAD works once the player is back;
- the S3 hard-reset (EN, through the CH343): the same, 1.5 s;
- the box reset: back up and reporting stopped in 2.4 s, but with
  audio-box 0.2.2 the player played on (no SHOW_TIME, so the modules
  stop, but the music went on) and refused LOAD as busy until the
  track ended. Fixed in 0.2.3: the box sends STOP to the player when
  it starts; LOAD then works at once. The bench check passes again on
  0.2.3 (19 of 19).
- A pulled UART wire: the box stops as in a stall, but its STOP may
  not reach the player. Since audio-player 0.2.3 the player stops on
  its own after 2 s with no command from the box. Tested by hanging the
  box mid-play (Ctrl-C: no polls, no STOP): the player stopped 1.85 s
  later, and LOAD worked once the box was back. The bench check passes
  on 0.2.3 (19 of 19). Not tried with a real wire pulled.

**A module following the real player (2026-12-01),**
`test_audio_box_follow.py`, COM16 (field-module 0.3.6) armed with no
igniters, 10 shows each run:
- Box 0.2.3 / player 0.2.3: 116 of 128. The box started its position at
  PLAY, but the player's first sample comes out a DMA buffer later
  (85 ms), so every play started 85 ms ahead and slewed back over a few
  seconds; the module locked onto the early position. SHOW_TIME against
  the module's clock +2 to +27 ms, worst 49.
- Box 0.2.4 / player 0.2.4 (the player says `OK PLAY n 85`; the box
  holds from_ms until then and sends the first SHOW_TIME then): 117 of
  128. Every cue lands a steady ~85 ms after the box's PLAY print, i.e.
  with the audio. SHOW_TIME error median -1 ms, 5-95% -7 to +11 (the
  fake clock: within +-1), and one 10-37 ms outlier per play, about 2 s
  after each PLAY. Still failing the 5 ms check.
- Traced on the box (its real loop, playing from the bridge): the
  positions it sends step within 6 ms of its clock; the STATUS round
  trip is 12-57 ms, so each poll's offset is +-20 ms noise and moves
  the box up to 5 ms (gain 1/4). That is the +-5 band. The outliers are
  not in what the box sends (ages and handling normal on the module);
  not found yet.
- Box 0.2.5 (the player's read time taken as 12 ms after the poll, not
  the middle of the round trip; gain 1/8): the box's SHOW_TIME steps
  within 3 ms of its clock in its real loop, and most messages reach
  the module within +-2-3 ms. Still 117 of 128: what is left is (1) the
  module's lock after every start and jump, 6-14 ms off and corrected
  over ~1 s, and (2) single-message spikes of +8 to +39 ms that mostly
  fall on cues firing (the 3 s cue, and 6 s). Neither comes from the
  box's follow (its first STATUS comes after the module's second
  message).
- A/B, the same box 0.2.5 on the fake clock (no player): also 117 of
  128, with the same lock errors and spikes (5-95% -7 to +12 ms, max
  +47). So they are not the player; the 2026-11-24 fake-clock run had
  none past +-2 ms. Since then the boards got the 2026-11-25 nRF image,
  on which "the field module now relays SHOW_TIME" (its commit,
  `e9434e1`), and field 0.3.6. Relaying looked the likely cause;
  the real one was the module stamping a held packet when Python got to
  it, not when it arrived (next item). With the player, the box does as
  well as on its own clock.
- Field 0.3.7 and the 2026-12-01 nRF image (2026-12-02): the module
  stamps each packet when it came off the air (`nrf_radio.rx_age_us()`).
  Follow test with the real player, 10 shows: 126 of 128. SHOW_TIME error
  median -1 ms, 5-95% -3 to +1, worst -7/+15; cues at most 6 ms past their
  own time. The two failures: one message +15 ms in show 8 (age and
  handling normal; cause not found), and show 10, stopped and disarmed
  mid-show (the ARM key read off ARM after it).
- The bench check's "SHOW_TIME on air" fails with a module on the
  network (19.7 frames/s over idle): the module relays it. The box sent
  83 in 34 s, as before.

**The DAC (2026-12-16):** the PCM5102A is wired to the S3 and works,
checked by ear, first played straight from the S3 (COM3's REPL,
`AudioPlayer`), then from the box:
- Track 7, the 1 kHz tone (48 kHz, quarter scale on both channels): the
  full 40 s, audible. 40,104 ms from `play()` to the end, so about 0.1 s
  over the track's length, which is the DMA buffer draining.
- Track 8, a 16 s synthesised tune, made to check the channels: left only
  for 4 s, right only for 4 s, then both. It sounded right and the
  channels are the right way round, so the DAC's right output is the one
  for the LTC. 16,098 ms from `play()` to the end.
- Track 8 again from the bridge (COM12) over the radio to the box, over
  the UART to the player: LOAD and PLAY ACKed first time, the position
  within about 0.2 s of the PC clock (status round trips included), ENDED
  at 16,000 ms, and it sounded right. ARM key on SAFE; COM16's module was
  on the network, disarmed.
- GPIO7 (XSMT) is not tied high on the module's side (it reads low with
  the pull-down on), so the player driving it low to mute shorts nothing.
  Whether GPIO7 is wired to XSMT, and so whether the mute works, was not
  checked.
- Not measured: the output delay (bench test 4) or the output levels.
- Opening COM3 with `mpremote` can reset the S3, and it then fails with
  "could not enter raw repl" while the board boots. Opening the port with
  DTR and RTS off avoids the reset.

**The SD card (2026-12-17):** a microSD module on the S3 (README, S3
table) with a 16 GB SDHC card. The player mounts it at start and plays
from it. Track 8 from the card, from the bridge over the radio to the box,
over the UART to the player: LOAD and PLAY ACKed, ENDED at 16,000 ms, and
it sounded clean. ARM key on SAFE, nothing armed. Getting there:
- The module is the common kind made for 5 V, with a 3.3 V regulator
  (AMS1117 type) and a level shifter. On the S3's 3V3 the regulator left
  the card short of voltage: it answered CMD0 and CMD8 but stayed busy in
  ACMD41 (the driver's `send_op_cond ... 0x107`). The S3's 5V pin is
  5 V in only (it read 1.1 V), so it can't power the module. Fix:
  the regulator bypassed (input soldered to output), the module on 3V3.
- The first card then started up but never sent a data block (CID, CSD
  and sector 0 all timed out), at every speed down to 400 kHz. A second
  card read at once. Some cards that work in a PC don't work over SPI.
- Soak test from the card (`soak_test.run(root="/sd/soak")`, 2026-12-17):
  a 5 min track at 48 kHz once and a 60 s track at 44.1 kHz twice, a
  1 kHz tone written to the card by the test. No dropouts: the longest gap
  between I2S writes 22.4 ms against an 85 ms buffer (20.9 ms against
  93 ms at 44.1 kHz), at most 2 gaps over 20 ms a play. Every play ended
  on time with `ENDED` (300,085 ms; 60,093 and 60,105 ms), the position
  within 1 ppm of the board's clock and at most 1.0 ms off that line,
  lowest free memory 7.6 MB. Gaps are a few ms longer than from flash
  (15.7 / 16.7 ms). The test tracks are left in `/sd/soak` (66 MB); the
  player only reads the card's top folder, so it ignores them.

**Step 4, still to do:**
1. A full-length real track from the box (the soak test from the card
   passed).
2. Bench test 4: a generated track on the player, the click and a module
   output on two scope / logic-analyser channels. Without LTC this is the
   one measurement of the output delay (the player's 85 ms is inferred);
   build what it finds into the box if it is off.

**The stall check (audio-player 0.3.1, 2026-12-17):** the player stops if
the gap between I2S writes reaches 80% of the DMA buffer (68 ms at 48 kHz,
74 at 44.1), and the box then stops the show. On COM3 since 2026-12-17;
the 16 s tune from the card, from the bridge through the box, played to
the end without tripping it. A real stall hasn't been made on hardware
(the PC tests cover it).

**Dropped for now (2026-12-17):** LTC. The box follows the player's own
sample position, which the soak tests put within 1 ppm of the clock, and
modules followed the box within -3 to +1 ms (5-95%). What LTC would have
added: the real output timing, and a stop if the audio stalls while the
player still answers; the stall check and bench test 4 cover those
instead. If it comes back: the native capture in the nRF image (C, next
to `nrf_radio`, tested against `ltc.py`, an image rebuild and a reflash of
the box) and the input circuit (design.md, "LTC input circuit"; parts
below). The music can use both channels meanwhile.

**Bench test 5, radio A/B (2026-12-17):** reliable pings from the bridge
with the box idle (A) and playing (B, sending SHOW_TIME), alternating, 4
rounds of 100 pings to each of the field module (COM16) and the box. Track
9 on the card (`009.wav`, 10 min of silence at 44.1 kHz) so the box plays
without sound. Nothing armed, key on SAFE.

| | Pings | Failed | Retried | Median | p95 | Max |
|---|---|---|---|---|---|---|
| Field module, idle | 400 | 0 | 0 | 60 ms | 94 ms | 120 ms |
| Field module, show | 400 | 0 | 1 | 76 ms | 115 ms | 556 ms |
| Box, idle | 400 | 0 | 0 | 69 ms | 98 ms | 125 ms |
| Box, show | 400 | 0 | 0 | 74 ms | 110 ms | 132 ms |

Every ping got through. The bridge heard 19-22 frames/s while playing,
against 2-3 idle (the box's SHOW_TIME plus the module relaying it, as on
2026-12-01). The cost is latency on the module: +16 ms median and +21 ms
p95 while it follows a show (it hears and handles every SHOW_TIME); the
one retry (556 ms) was also on the module during a show. The box itself
barely changes (+5 ms median). In chase mode the cues run from the
module's own clock, so this delays commands, not cues. To rerun: play
track 9 from the box and run `reliable_ping_load.py` against the module.
Rerun the same day after the bridge and the box moved to the
2026-12-01 nRF image: the same results (none failed, 1 retry on the module
during a show; module 61 to 76 ms median, box 68 to 74 ms).

**Other open items:**
- Bench test 3b with two modules at once: needs a second module (the old
  dummy is now the box).
- The app's "Arm all" would fail on the box: step 5 must leave device type
  0x30 out.
- Other field boards may have a dead 32 kHz crystal like COM16: they print
  `LFCLK on RC` at boot (field 0.3.5 calibrates it, +389 ppm on COM16).

## The bench now

| Port | Board | Runs |
|---|---|---|
| COM12 | USB bridge | usb-master-0.4.7 (backup of 0.4.6 in `dist/bridge_backup_20261124_131832`) on the 2026-12-01 Nightfire Radio image since 2026-12-17 (files backed up in `dist/bridge_backup_20261217`) |
| COM3 | ESP32-S3 DevKitC-1 N16R8 (CH343 USB-serial), the player | MicroPython 1.29.0 (`ESP32_GENERIC_S3`, `SPIRAM_OCT`; image in `dist/micropython_esp32s3/`), audio-player 0.3.3 since 2026-12-23 with the S3 pins (0.3.0 to 0.3.2 kept as `player_main_030.py` to `player_main_032.py`); its RGB LED shows the controller link (README). On its flash, in `/tracks`, all 48 kHz: `007.wav` (40 s, 1 kHz tone), `008.wav` (16 s tune: left, right, both) and `Finale Song.wav` (track 35665, a 10 s cut of track 7, not music); about 1.9 MB free. UART wired to COM18 (GPIO17 to P0.08, GPIO18 to P0.06, GND). PCM5102A DAC wired since 2026-12-16 (README, S3 table). microSD module since 2026-12-17 (regulator bypassed, on 3V3) with a 16 GB SDHC card holding `007.wav`, `008.wav` and `009.wav` (10 min of silence, for radio tests); with the card in, the player plays from it, not from `/tracks`. The factory LED demo was erased |
| COM16 | Field module, Pro Micro nRF52840 clone, uid 0xD96E30DD | field-module 0.3.8 on the 2026-12-01 Nightfire Field image since 2026-12-17 (backup of 0.3.7 in `dist/field_backup_COM16_20261217`); no working 32 kHz crystal; all 24 cues open (no igniters). Since 2026-12-17 it boots with a startup fault, "595 chain no q7s feedback" (0.3.7 too): it refuses ARM and resistance scans until the 74HC595 chain or its Q7S wire (P1.00) is checked |
| COM18 | Old LCD dummy, nice!nano, uid 0x62A75130 | audio-box 0.2.7 (since 2026-12-23, over the air) with `PLAYER = "uart"` (the S3 on COM3) on the 2026-12-01 Nightfire Audio image since 2026-12-17 (files backed up in `dist/audio_box_backup_COM18_20261217`); for the fake clock again, reinstall with `-ConfigPath audio_box/configs/audio_box.py`. To make it a dummy again: `upload_nrf_dummy.ps1 -Port COM18 -ConfigPath main/configs/dummy_lcd.py`, and flash the field image (`flash_nrf52840_uf2.ps1 -Device field`) so it is named Nightfire Field |

## Parts to order

For the player (step 4):

| Part | How many | Why / notes |
|---|---|---|
| ESP32 dev board | 0 (have one) | The ESP32-S3 DevKitC-1 on COM3 runs the player (`player_config_s3.py`); a classic ESP32 DevKit also works (`player_config.py`) |
| PCM5102A I2S DAC module | 0 (have one; 1 for a spare) | Wired to the S3 and working (2026-12-16). The common modules have solder jumpers for SCK, FMT, FLT, DEMP and XSMT; set them as in the README wiring table |
| microSD card module, SPI, 3.3 V | 0 (have one) | Wired and working (2026-12-17). A module with a 5 V regulator needs it bypassed to run on 3V3; a plain 3.3 V module (no regulator) avoids that |
| microSD card, 8–32 GB | 0 (have one) | Formatted FAT32. Not every card works over SPI: the first one tried didn't |
| 3.5 mm stereo jack breakout | 1 (optional) | Only if the DAC module has no L/R pins: left channel to the amplifier or a powered speaker. Not the module's own jack for listening: the LTC buzz is on the right |

For the LTC input to the nRF (not needed while LTC is dropped):

| Part | How many | Why / notes |
|---|---|---|
| 1 µF capacitor (film or ceramic) | 2 | AC coupling from the DAC's right output |
| 100 kΩ resistors | 4 | Bias the signal to half the supply |
| 10 kΩ resistors | 2 | Series resistor into the nRF pin (was 1 kΩ: too little protection if a full-scale signal gets onto the right channel) |
| Comparator, e.g. TLV3201 or LM393 (optional) | 1–2 | Only if the nRF's own comparator turns out too noisy |

For measuring and more modules:

| Part | How many | Why / notes |
|---|---|---|
| Logic analyser, 8 channels, 24 MHz (or a 2-channel scope) | 1 | End-to-end timing without USB in the path (bench test 4): the left-channel click against a module output. The USB-print method can't resolve 10 ms |
| nice!nano (nRF52840), genuine | 1–2 | A second module for bench test 3b (two modules at once), and a board with a working 32 kHz crystal |
| Breadboard, jumper wires, USB cables | a few | Wiring the player and the LTC input |
| 5 V supply (USB charger) | 1 | Powering the ESP32 and DAC away from the PC |

## When the parts arrive

1. (Done: the S3 has MicroPython and the player, and the DAC and SD card
   are wired and work.) For bench test 4, copy a test track to the card: `py -3 audio_box/tools/make_ltc_track.py 007.wav
   --seconds 60 --cues 500,1500,3000`, install the player with
   `scripts/install/upload_audio_player.ps1 -Port COM3 -Board esp32s3` if
   the player changed. Run `player_main.selftest()` for a tone.
2. (The UART is wired, COM18 runs `PLAYER = "uart"`, and the bench test
   passes through the player from flash.) Run
   `scripts/bench/test_audio_box_bench.py --track N --track-ms LENGTH`
   again with the track on the SD card.
3. Then bench test 4 with the logic analyser.
