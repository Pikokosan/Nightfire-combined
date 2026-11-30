# SX1262 Radio Design (US 915 MHz)

Status: draft, branch `sx1262-radio`, written 2026-11-30. Nothing here is
decided or built. It weighs moving every Nightfire radio (bridge, field
modules, dummies, audio box) from the nRF52840's 2.4 GHz radio to a
Semtech SX1262 on 902–928 MHz, and says what to measure before deciding.

The mesh itself ([mesh_radio_design.md](mesh_radio_design.md)) stays: the
frame format, duplicate keys, class F and class R, the bridge's route
cache. What changes is the radio under it and the timing numbers in it.

## Why look at it

- **Range and penetration.** 915 MHz loses about 8.5 dB less than
  2.44 GHz over the same distance (free space), goes round people,
  vehicles and mortar racks better, and the SX1262 transmits at up to
  +22 dBm against the nRF's +8 dBm. Rough link budgets (datasheet
  sensitivities, no antenna gains):

  | Radio | TX | Sensitivity | Budget | vs today |
  |---|---|---|---|---|
  | nRF52840, 1 Mbit (today) | +8 dBm | about −95 dBm | 103 dB | — |
  | SX1262 GFSK 250 kbps | +22 dBm | about −104 dBm | 126 dB | +23 dB, +8.5 dB for the band |
  | SX1262 LoRa SF5 / 500 kHz | +22 dBm | about −112 dBm | 134 dB | +31 dB, +8.5 dB for the band |
  | SX1262 LoRa SF7 / 500 kHz | +22 dBm | about −117 dBm | 139 dB | +36 dB, +8.5 dB for the band |

  Every 6 dB roughly doubles the range, so even GFSK is several times
  today's range. If one hop covers a whole show site, the relay layer can
  stay switched off in normal shows.
- **2.4 GHz is crowded at shows**: phones, Wi-Fi hotspots, Bluetooth
  speakers, drone links. 915 MHz is quieter, though not empty (LoRaWAN,
  meters, Meshtastic).
- **The radio receives on its own.** The SX1262 keeps a received packet
  in its buffer and raises DIO1, so the host isn't deaf while its loop is
  busy (today the nRF only hears what arrives while it sits in `recv()`).
  It holds one packet at a time, so the driver must read it out before
  the next one lands: with frames 1–17 ms long that is a far easier
  deadline than today's 0.3 ms.

What it costs:
- Every node needs new hardware (see Hardware).
- Frames are 4–60 times longer on air, so the mesh timing changes.
- A 915 MHz antenna is bigger (a quarter wave is about 8 cm).
- A new native radio driver, and every bench test redone.

## The rules: FCC Part 15.247, 902–928 MHz

This is a summary to plan with, not legal advice. Check it against the
current text of 47 CFR 15.247 before building anything.

| Route | Main conditions | Power | Use |
|---|---|---|---|
| **Digital modulation (DTS)** | 6 dB bandwidth at least 500 kHz; power density at most 8 dBm in any 3 kHz | 1 W conducted (+30 dBm), antennas up to 6 dBi without reducing it | **This one.** No duty cycle or dwell limits |
| Frequency hopping | Under 250 kHz wide: at least 50 channels, at most 0.4 s on one in 20 s. Wider: at least 25 channels, 0.4 s in 10 s, 0.25 W | 1 W / 0.25 W | Avoid: every node must hop in step, and a module that loses the pattern has to find it again. Too fragile for a firing system |

- Buy boards or modules with their own FCC ID and keep the radio within
  what that grant covers (modes, power, antenna). A grant tested with LoRa
  at 125 kHz with hopping doesn't automatically cover our settings; check
  the grant's test report for 500 kHz DTS operation.
- **LoRa at 500 kHz** is the clean DTS case: its 6 dB bandwidth is close
  to 500 kHz by design, and it is how US 500 kHz LoRa channels are used.
- **GFSK** qualifies only if its measured 6 dB bandwidth is 500 kHz or
  more. At 250–300 kbps that needs a deviation near the SX1262's top end,
  and it is borderline: measure it (see Phase 0). Its energy is also more
  peaked than LoRa's, so the 8 dBm / 3 kHz limit may cap its power below
  +30 dBm (at +22 dBm, the SX1262 alone, it is likely fine; with the
  Heltec V4's front end at +28 dBm, measure).

## Airtime

Frame sizes from `main/nfcp.py` plus the mesh header (`network_id` 2 +
mesh 9, + `age` 2 when timed): SHOW_TIME 27 bytes, unique FIRE 28 bytes,
group FIRE 26 bytes. Times in ms, explicit header, CRC on, coding rate
4/5, preamble 8 symbols (12 for SF5/SF6); GFSK with a 4-byte preamble,
4-byte sync word, length byte and CRC. Worked out with the SX1261/2
datasheet formulas; check them on hardware with the TX-done interrupt.

| Mode | SHOW_TIME (27 B) | FIRE (28 B) | Raw bit rate |
|---|---|---|---|
| nRF 1 Mbit (today) | 0.28 | 0.29 | 1 Mbit/s |
| GFSK 300 kbps | 1.0 | 1.0 | 300 kbit/s |
| GFSK 250 kbps | 1.2 | 1.3 | 250 kbit/s |
| LoRa SF5 / 500 kHz | 5.5 | 5.5 | 62.5 kbit/s |
| LoRa SF6 / 500 kHz | 9.8 | 9.8 | 37.5 kbit/s |
| LoRa SF7 / 500 kHz | 16.7 | 16.7 | 21.9 kbit/s |
| LoRa SF8 / 500 kHz | 30.8 | 30.8 | 12.5 kbit/s |

What the channel carries while a show plays (SHOW_TIME every 250 ms, 3
copies each, so 12 a second, from `audio_box/main/audio_main.py`):

| Mode | SHOW_TIME load | One FIRE, 3 copies | One FIRE flooded (≈7 frames) |
|---|---|---|---|
| nRF 1 Mbit | 0.3% | 0.9 ms | 2 ms |
| GFSK 250 kbps | 1.5% | 4 ms | 9 ms |
| LoRa SF5 / 500 | 6.6% | 17 ms | 39 ms |
| LoRa SF7 / 500 | 20% | 50 ms | 117 ms |

Bulk traffic (script upload, OTA) is the slow part on LoRa: SF5 / 500 kHz
moves a 252-byte frame in about 34 ms, so roughly 5 kB/s at best before
replies and retries; SF7 about a third of that.

## Choosing a mode

| | GFSK 250–300 kbps | LoRa SF5 / 500 | LoRa SF7 / 500 |
|---|---|---|---|
| Timing design | Almost unchanged | Gaps scaled up | Gaps scaled up, fewer copies |
| Range gain | Good (+31 dB with the band) | Better | Best |
| Interference | Plain FSK, any in-band signal hurts | LoRa rejects narrowband noise and can receive below the noise floor | Same, more margin |
| FCC (DTS) | Must measure the bandwidth | Clean | Clean |
| Bulk transfer | Fast | ~5 kB/s | ~2 kB/s |

**Proposal:** build the driver for both modes (the SX1262 switches with
one command) and pick after Phase 0. The likely answer is **LoRa SF5 or
SF6 at 500 kHz**: legally clean, a big range gain, and short enough that
SHOW_TIME and FIRE stay cheap. SF7 only if a real site needs it.

## Hardware

Two ways, from the earlier discussion. A keeps more of what exists.

**A. nRF52840 + SX1262 (preferred).** The nRF stays the processor; the
SX1262 is the radio. The MicroPython nRF image, the field code, the RC
clock calibration and the audio box's LTC capture (COMP → PPI → TIMER)
all stay. The nRF can also stamp the SX1262's DIO1 edge in hardware
(GPIOTE → PPI → TIMER capture), so sync stays at microseconds.

| Board | Notes |
|---|---|
| RAK4631 (WisBlock core) | nRF52840 + SX1262 in one module, has an FCC ID. Needs a WisBlock base board |
| Heltec Mesh Node T114 | nRF52840 + SX1262 on one board. Check its FCC ID |
| nice!nano / Pro Micro + SX1262 module over SPI | Keeps today's boards. Modules such as Ebyte E22-900M22S or Waveshare Core1262-HF; check each one's FCC ID. Needs 7 pins: SCK, MOSI, MISO, NSS, BUSY, DIO1, RESET (some modules add RXEN/TXEN). Count free pins on the field module carrier first |

The nRF52840's own 2.4 GHz radio stays on these boards. It could be kept
for bulk transfers at close range (script upload, OTA at 1 Mbit) while
commands and time go over 915 MHz. Not planned, but cheap to leave open.

**B. ESP32-S3 + SX1262 (Heltec WiFi LoRa 32 V4 and similar).** The audio
box becomes one board (player and radio), but the field image, the RC
calibration, `nrf_radio` and the LTC capture plan are all redone for the
ESP32, and one MicroPython interpreter has to feed I2S and run the radio
at once. Not proposed. The V4 is still a good **player** under A, with
its LoRa radio unused.

**Audio box under A:** an nRF52840 + SX1262 board for the radio and LTC,
and the ESP32 player (S3 DevKitC or Heltec V4) on UART, as today.

## Driver: `sx1262_radio`

A native C module in the MicroPython nRF image, next to `nrf_radio`, with
the **same Python API**, so the bridge, module and box code mostly don't
change:

| Call | Today (`nrf_radio`) | `sx1262_radio` |
|---|---|---|
| `init()` | Radio on, base address, channel | SPI, reset, calibrate, set mode (LoRa or GFSK), sync word, frequency, power |
| `send(buf)` | CCA, send | CAD (LoRa) or RSSI (GFSK) check, write buffer, TX, wait for TX-done |
| `recv()` | Next frame from the background buffer | Same: a DIO1 interrupt reads each packet into a ring buffer in C |
| `last_rssi()` | RSSI of the last frame | Packet RSSI (and SNR in LoRa) |
| `channel(n)` | 2400 + n MHz | n into the channel table below |
| `noise_sample()` | Channel RSSI | Instantaneous RSSI |
| `stats()` / `clear_stats()` | Counters | Same counters, plus CRC errors and header errors |
| `device_id32()` / `device_id()` | FICR | Unchanged (still the nRF's FICR) |
| new: `rx_stamp_us()` / `tx_stamp_us()` | — | DIO1 edge time from the hardware capture, for the time code |
| new: `airtime_us(n)` | — | Time on air for an n-byte payload in the current mode |

- **Keeping networks apart.** Today the base address `0x67676767` (mesh:
  a new one) keeps other gear out. GFSK has a sync word of up to 8 bytes
  that does the same. LoRa's sync word is one byte with few safe values,
  so other LoRa gear on the same channel and settings will be received;
  `network_id` and the mesh header CRC already reject it, at the cost of
  airtime.
- **Channel table.** 500 kHz channels from 903.0 MHz in 0.6 MHz steps
  (903.0 … 927.0, 41 channels), so `SET_RADIO_CHANNEL` keeps working with
  a new meaning. To decide: the default, and whether to avoid the
  LoRaWAN 500 kHz downlink channels (923.3 + 0.6n).
- **Power.** Default +22 dBm on the SX1262 alone. Boards with a front
  end (Heltec V4) need their PA enable pins driven and the power checked
  against the grant.

## Mesh changes

The frame format, keys, classes and route cache stay. Numbers change:

- **Originator repeats.** The gap must be longer than a frame:
  `airtime + random(2–6 ms)` instead of 8–12 ms. Keep 3 copies; with LoRa's
  margin, 2 may be enough (measure loss in Phase 0).
- **Relays off by default** if Phase 0 shows one hop covers a site
  (`MESH_MAX_HOPS = 1`), and on per show when it doesn't. When on, the
  relay wait becomes `airtime + (rssi + 115) × k + random`, with RSSI
  clamped to the new sensitivity (about −115…−60 dBm), and k chosen so
  the spread covers about two frames.
- **CCA.** LoRa: channel activity detection (CAD) before sending, a few
  symbol times. GFSK: RSSI threshold, as today.
- **Time code.** `age` stays (100 µs units). The relay hold time is
  measured from the RX DIO1 stamp to the TX start; the airtime is known
  from the length (`airtime_us()`), so `MESH_HOP_LATENCY` and
  `MESH_RX_LATENCY` become airtime plus a small calibrated constant.
  Receivers stamp RX-done and subtract the frame's airtime to get when it
  started.
- **Discover.** Reply backoff (250–500 ms now) must fit many more 5–17 ms
  replies; widen it, or scale it with the number of modules expected.
- **Master-link failsafe** (15 s) and the 250 ms SHOW_TIME gap stay. If
  SF7 is chosen, consider SHOW_TIME every 500 ms (the box's and modules'
  clocks hold within 2 ms over that).
- **Latency targets** become, at SF5 / 500 kHz: under 10 ms direct for
  FIRE (one frame plus driver time), sync within ±2 ms as now.

## Plan

**Phase 0: measure (two boards, no Nightfire code).**
1. Two nRF52840 + SX1262 boards (or two Heltec V4s, which only need the
   radio side for this) running a test script: ping-pong at GFSK 250 kbps,
   LoRa SF5, SF6 and SF7 at 500 kHz.
2. Airtime from TX-done against the table above.
3. RX-done stamp jitter between two boards (sync accuracy).
4. GFSK bandwidth: an RTL-SDR or spectrum analyser on the GFSK settings;
   does the 6 dB bandwidth reach 500 kHz?
5. Range at a real show site: packet loss and RSSI against distance, at
   ground level, through the racks. Decides the mode and whether relays
   are needed.

**Phase 1: driver.** `sx1262_radio` in C with the API above, the DIO1
capture, both modes. Python tests against `nrf_radio`'s behaviour.
New image name (for example Nightfire Radio 915).

**Phase 2: mesh numbers.** The changes above behind config values, so the
same code runs on both radios while 2.4 GHz boards still exist.

**Phase 3: bring-up.** Bridge, one field module and the audio box on
SX1262. Rerun bench tests 3 (box and module), 4 (end-to-end timing with
the logic analyser) and 5 (`reliable_ping_load.py`).

**Phase 4: field test** at a site, with the whole bench.

## Open questions

- Which board for modules: RAK4631, T114, or an SX1262 module added to
  the current carrier? Depends on free pins, the enclosure and FCC IDs.
- GFSK or LoRa, and which SF (Phase 0).
- Keep 2.4 GHz alongside for bulk transfers, or 915 MHz only?
- Mixed networks: the mesh doc already rules them out, so every node
  changes at once. Does the bridge need both radios during the move?
- The app: the radio channel setting needs the new channel table and a
  mode setting.
