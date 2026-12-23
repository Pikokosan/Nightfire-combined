# Audio Box and Timecode Sync Design

Status: draft, 2026-11-24. Steps 1 (module side), 2 (bridge and app) and
the firmware half of step 3 (audio box on a fake clock) are implemented and
tested in unit tests and the simulator (since removed; see Testing). On hardware so far: the box with
the bridge (bench test 3a) and one field module following it (3b, two
runs). See Build order.

An audio box is a new node on the mesh. It plays a show's soundtrack and
broadcasts the show position, and armed field modules fire their cue
scripts in time with the music. The bridge stays in command: it loads,
arms, starts and stops. The audio box only supplies the clock.

## Goals

- **Cues follow the music**, not the bridge's clock. If the soundtrack starts
  late, pauses or plays slightly fast, the cues follow it.
- **The box is triggered from the bridge.** The app picks a track and
  starts it through the bridge, like any other command.
- **±10 ms between modules and the music** (the target), at the mesh's
  default 2 hops.
- **The box adds no new way to fire.** It cannot arm, start, step or fire
  anything. Without a START from the bridge naming it, its broadcasts do
  nothing.
- **Fail-stop.** If the music or the operator link goes away, modules stop.

Out of scope for now:
- more than one audio box in a show;
- SMPTE input from outside equipment (a mixing desk, QLab) without the
  box playing the track itself. The decoder below would handle it, but the
  start and stop commands assume the box is the player;
- authentication (none today; see Safety).

## What exists today

| Piece | Behaviour | Where |
|---|---|---|
| TIME_SYNC (0x75) | Master clock to modules, corrected by the mesh age field and the arrival time (`rx_us`). | `module_script.py` `time_sync()` |
| SCRIPT_START (0x72) | `script_id(2) delay(2) offset(4) start_master_ms(4)`. Modules then run on their own clock. | `module_script.py` `handle_start()` |
| SCRIPT_HEARTBEAT (0x74) | `script_id(2) elapsed_ms(4)`. Modules use it only as a keep-alive (1500 ms timeout); `elapsed_ms` is ignored. | `handle_heartbeat()` |
| Timed frames | Frames for the commands in `MESH_TIMED_CMDS` (START, TIME_SYNC) carry an age field that every hold and relay adds to. | `mesh.py` |
| Sender identity | Every mesh frame carries a 4-byte `origin`, saved as `pkt["mesh_origin"]`. The NFCP source byte is no use: modules and the bridge both use node id 1. | `mesh.py`, `module_link.py` |
| Broadcast filter | Modules decode only the broadcast commands in a fixed list (ARM, DISARM, DISCOVER, KEEPALIVE, SCRIPT_START/STOP/HEARTBEAT, TIME_SYNC, PAIR). They don't check who sent them. | `nfcp.py` `_decode()` |
| Master bridge filter | The app may send SCRIPT_START only to one module at a time, and only as exactly 12 data bytes. | `usb_master_control.py` `_master_unique_valid()` |

So the mesh can already carry a node's own broadcasts with age correction.
What's missing is a command for "show position", modules that follow it,
and bridge rules that let the app use it.

## How a show runs

```
app ──USB──> bridge ──mesh──> field modules
                    └─mesh──> audio box ──mesh (SHOW_TIME)──> field modules
```

1. **Load.** The app loads the cue script into each module (SCRIPT_CLEAR /
   SCRIPT_LOAD, unchanged). It sends AUDIO_LOAD to the box with the track
   id. The box checks the track exists and ACKs; AUDIO_STATUS_REQ then
   gives its length.
2. **Arm.** Modules are armed as today. The box has nothing to arm.
3. **Start.** The bridge sends each module a SCRIPT_START in *chase* mode
   that names the box's unique id and the track id. Modules reply
   "waiting for timecode" and fire nothing yet. The bridge then sends
   AUDIO_PLAY to the box.
4. **Run.** While the track plays, the box broadcasts SHOW_TIME 4 times a
   second. Each module locks to the first one and then keeps
   correcting (see Module behaviour). The bridge keeps sending
   SCRIPT_HEARTBEAT as today.
5. **Stop.** SCRIPT_STOP from the bridge stops the modules, and AUDIO_STOP
   stops the box. The app sends both. Disarm and the bridge's ARM key work
   exactly as today.

## Protocol

Proposed command numbers, in the free 0x77–0x7E range (check against the
app's `bridge_codec.dart` before using them):

| Cmd | Name | Sent by | Kind | Data |
|---|---|---|---|---|
| 0x77 | SHOW_TIME | audio box | broadcast, timed | `track_id(2) position_ms(4) state(1)` |
| 0x79 | AUDIO_LOAD | bridge | unique, reliable | `track_id(2)` → ACK |
| 0x7A | AUDIO_PLAY | bridge | unique, reliable | `track_id(2) from_ms(4)` → ACK |
| 0x7B | AUDIO_STOP | bridge | unique, reliable | `track_id(2)` → ACK |
| 0x7C | AUDIO_STATUS_REQ | bridge | unique, reliable | none → AUDIO_STATUS_RSP |
| 0x7D | AUDIO_STATUS_RSP | audio box | response | `track_id(2) position_ms(4) state(1) level(1) [length_ms(4)]` |

The track length moved from AUDIO_LOAD's ACK to AUDIO_STATUS_RSP, so every
command gets the plain 2-byte ACK. `length_ms` is optional (8 or 12 bytes).

SHOW_TIME `state`: 0 stopped, 1 playing, 2 paused, 3 ended.

**SCRIPT_START, chase mode.** It's sent to one module at a time, as today,
as 18 bytes (`NFCP.build_script_start_chase()`):

```
script_id(2) audio_offset_ms(2, signed) unused(8) source_uid(4) track_id(2)
```

- 18 bytes or more means chase mode. The first 12 bytes keep their usual
  places so the length is the only switch; in chase mode the delay field
  carries the audio offset and the offset and master-time fields are
  unused (zero).
- `audio_offset_ms` is per show: positive fires every cue later than the
  music, negative earlier (amplifier delay, speaker distance).
- `source_uid` 0 is refused (NACK_INVALID_VALUE).
- A chase-aware module ACKs with **ACK_CHASE (0x06)** instead of ACK_OK.
  An older module reads the first 12 bytes, ACKs ACK_OK and would start
  on its own clock without the music. So **the app must treat an ACK_OK
  to a chase START as "not supported" and send that module SCRIPT_STOP**,
  and should refuse a chase show unless every target reports a firmware
  version that supports it (INFO_REQ).

**Done in step 1:**
- `mesh.py`: 0x77 is in `MESH_TIMED_CMDS`.
- `nfcp.py`: CMD_SHOW_TIME, the SHOW_* states, ACK_CHASE,
  `SCRIPT_START_CHASE_BYTES`, the two builders, and SHOW_TIME in the
  broadcast lists (builder and decoder).
- `module_link.py`: a SHOW_TIME doesn't refresh the master-link timer
  (`last_rx_ms`). Before this, every broadcast a module heard counted as
  hearing the master, so an audio box would have held off the link-loss
  auto-disarm. Any other node's broadcasts still count, as before.
- `module_script.py`: chase mode (Module behaviour, below).

**Done in step 2 (bridge usb-master-0.4.7):**
- `usb_master_control.py`: SCRIPT_START with 12 or 18 bytes; AUDIO_LOAD,
  AUDIO_PLAY, AUDIO_STOP and AUDIO_STATUS_REQ to one node, with their
  exact lengths. Chase START stays in `MASTER_ARMING` (ARM key on, module
  armed through this bridge). The AUDIO_* commands need neither, since
  they can't fire; AUDIO_STOP joins the stopping commands, so it goes out
  even after the app session has expired. SHOW_TIME from the app is
  refused: only the box sends it.
- `nfcp_frame.py`: the new command numbers and START lengths. `nfcp.py`:
  the AUDIO_* numbers and builders.
- The bridge passes only module replies to USB (`radio_reply()` in
  `usb_monitor_nfcp.py`), so SHOW_TIME never reaches the app; the app takes
  the show position from AUDIO_STATUS_RSP. (Corrected after the step 3
  bench test: this note used to say the bridge passed SHOW_TIME on.)

**Done in step 2 (app):** see App behaviour, below.

**Rate: 4 SHOW_TIME a second (every 250 ms), not 10.** Measured in the
simulator (`audio_chase`, below): at 10 a second, the module 2 hops out
lost 4 bridge heartbeats in a row in 2 of 12 runs and stopped its show
(heartbeat timeout), because every message is 3 box repeats plus 2 copies
from each relaying module, and handling them keeps the modules busy. At
4 a second, 20 of 20 runs passed. Drift between messages is still
negligible (500 ppm over 250 ms is 0.13 ms), and 1500 ms of timecode loss
is 6 missed messages.

**Load.** Estimates:
- *Airtime.* A SHOW_TIME frame is 25 bytes (29 relayed) plus 8 bytes of
  radio overhead: about 0.3 ms at 1 Mbit/s. With 3 repeats and relays,
  about 1–3 ms per message.
- *CPU, and with it deaf time.* Handling a script heartbeat takes a module
  about 3 ms, and each duplicate copy about 0.7 ms
  ([mesh_radio_design.md](../docs/mesh_radio_design.md)). With several copies of
  each message heard, that's a few % of every module's time at 4 a second. The bridge hears SHOW_TIME too, and the
  bridge only listens while it's inside `recv()`, so this costs it
  reliable-delivery retries. If the bridge's background-receive firmware
  isn't in use by then, the bridge should drop SHOW_TIME right after the
  mesh header check, before decoding it.
- Nothing reliable waits on SHOW_TIME, so a lost message only means the
  next one is used.

## Module behaviour

State in `ScriptEngine` (`module_script.py`), used only after a chase
START:

| Field | Meaning |
|---|---|
| `chase_source`, `chase_track` | Who to follow, from the START |
| `chase` | `None`, `"wait"`, `"lock"` or `"pause"` |
| `chase_heard_ms` | Local time of the last SHOW_TIME accepted |
| `chase_offset_ms` | The START's audio offset |
| `chase_jumps` | Jumps seen; shown in the INFO status text with the state |

**Accept a SHOW_TIME only if** chase is on, the script is running,
`pkt["mesh_origin"] == chase_source`, the track id matches and firing is
allowed (armed, no fault). Anything else is ignored.

**Work out where the show is.** For an accepted SHOW_TIME:

```
sent_ms = arrival_ms(pkt) - age_ms(pkt)          # when the box read position
implied = sent_ms + chase_offset_ms - position_ms
error   = implied - start_ms
```

`arrival_ms()` and `age_ms()` already existed for TIME_SYNC. The box sends
with the mesh age counting from the moment it read the position.

**Lock** (first SHOW_TIME, resume after a pause, or a jump):
`start_ms = implied`, then cues more than `CHASE_LATE_MS` (100 ms) overdue
are skipped: `next_index` moves forward past them, never back. A cue less
than 100 ms overdue still fires at once, so a cue at 0 ms isn't lost to the
first message's delay.

**Locked: correct gently.**

| `abs(error)` | Action |
|---|---|
| ≤ 2 ms (`CHASE_DEADBAND_MS`) | Nothing (noise) |
| ≤ 250 ms (`CHASE_JUMP_MS`) | Move `start_ms` by `error / 2`, at most 10 ms (`CHASE_STEP_MS`) per message |
| > 250 ms | A jump: lock again at once |

**Jumps.**
- Forward: the cues jumped over are skipped (printed as `SCRIPT CHASE skip
  N cues`), not fired. Without this, `run()` would fire every overdue cue
  in one pass.
- Backward: `next_index` never moves back, so cues already fired never fire
  again; the module waits for the music to catch up.
- Each jump is printed (`SCRIPT CHASE jump N ms`) and counted.

**SHOW_TIME state.** Paused: hold, fire nothing, stay armed, and lock again
when it plays. A pause has no time limit while SHOW_TIME and the bridge
heartbeat keep coming; the operator can stop. Ended or stopped: stop the
script and outputs.

**Timecode loss.**
- Locked or paused: no accepted SHOW_TIME for `chase_timeout_ms` (1500 ms)
  stops the script and outputs (`SCRIPT stopped - timecode lost`). Until
  then the module freewheels on its own clock: at 500 ppm drift, 1.5 s of
  freewheeling costs under 1 ms.
- Waiting: no SHOW_TIME within `chase_wait_ms` (10 s) of the START stops it
  (`timecode never came`).

**The bridge heartbeat still applies.** Losing SCRIPT_HEARTBEAT stops the
show exactly as today. Both liveness checks must pass for cues to fire.

## App behaviour

`MasterController.startChase(boxUid:, trackId:, audioOffsetMs:)` in
`master_controller.dart` (step 2). No screen calls it yet; that is step 5.

**Before anything is sent** it refuses the show unless:
- the script is uploaded and every script module is armed;
- the bridge runs usb-master-0.4.7 or later (`bridgeSupportsChase()`);
- every script module's INFO says field-module 0.3.3+ or nrf-dummy 0.2.3+
  (`moduleSupportsChase()`);
- the box isn't one of the script modules, and the track id, box UID and
  offset are in range.

**Start.**
1. Bridge heartbeats begin (every 200 ms, as for a timed run): the modules
   need them while they wait for the music. No TIME_SYNC is sent.
2. Each module in turn: read its fire counter, send the chase START,
   then read its output state.
   - ACK_CHASE: it must then report armed and running.
   - ACK_OK: the module would run on its own clock. The app sends it
     SCRIPT_STOP and stops the show.
   - Anything else (a NACK): the show stops.
3. AUDIO_PLAY to the box.
4. If starting takes over 8 s (`chaseStartBudgetMs`), the show stops. The
   first modules give up after 10 s without SHOW_TIME.

Any failure here is an emergency stop: STOP and DISARM broadcasts, plus
AUDIO_STOP to the box.

**Running.**
- Once a second (every 5th heartbeat) the app reads AUDIO_STATUS_REQ.
  The position it reports drives the app's elapsed time.
- The run ends with an emergency stop if:
  - 3 reads in a row go unanswered;
  - the box reports another track;
  - the box reports `stopped`.
- `paused` keeps the run going. `ended` finishes it:
  1. STOP broadcasts.
  2. Each module's fire counter is read. The cues that didn't fire
     (jumped past, or timecode lost) are counted and shown.
  3. Every module is disarmed and confirms it, as for a timed run.
- The modules don't depend on these reads: they follow SHOW_TIME and stop
  on their own. The reads only tell the app where the show is and when it
  is over.

**Operator controls.**
- Pause is refused: the music sets the time, so a resume couldn't line up
  with it.
- Stop halts the modules (STOP broadcast, then a unique STOP to each one)
  and then sends AUDIO_STOP. The modules stay armed.
- Emergency stop and disarm work as for any run, and also send AUDIO_STOP.

## Audio box

**Hardware.**
- nice!nano (nRF52840) running the mesh code shared with the field modules.
  It pairs like a field module and has its own unique id.
- **Player: an ESP32 with a PCM5102A I2S DAC and an SD card** (decided
  2026-11-24). It plays stereo WAV files from the SD card and takes
  commands from the nRF over UART (see Step 4 plan). Chosen over a
  DFPlayer Mini for cleaner audio and an exact sample position.
- The player's right channel (LTC, from the track) goes back into the nRF:
  AC coupling, bias to mid-supply, then the nRF COMP peripheral or an
  external comparator (see LTC input circuit). The left channel goes to
  the amplifier.
- Optional: a level detect on the left channel, so the box can report "no
  audio" (the `level` byte in AUDIO_STATUS_REQ).

**Why decode its own output.** The position the box sends is then what
the speakers are actually playing, not what the player says it's doing. If
playback stalls or the cable comes out, the timecode stops, and the modules
stop. Cheap MP3 players report position only in whole seconds, if at all.
A player that reports its exact sample position could skip the decoder,
but loses that check. (Dropped for now, 2026-12-17: see Open questions.)

**LTC input circuit** (proposed 2026-12-16; not built or tested yet).

```
                                 3.3 V (nice!nano)
                                   |
                                 100 k
                  1 uF             |          10 k
PCM5102A right ----||--------------+---------/\/\/------- P0.02 (AIN0, COMP)
                                   |
                                 100 k
                                   |
PCM5102A GND ----------------------+--------------------- nice!nano GND
```

- *1 µF:* blocks DC. With the two 100 kΩ (50 kΩ in parallel) it cuts off
  at about 3 Hz, far below LTC's 1.2-2.4 kHz. An electrolytic goes with
  its + side to the nRF.
- *2 × 100 kΩ:* hold the pin at 1.65 V. Fed from the nice!nano's 3.3 V, not
  the ESP32's, so the midpoint follows the comparator's reference (VDD).
- *10 kΩ:* limits the current into the pin. LTC at -10 dBFS swings the pin
  about 0.7 to 2.6 V. A full-scale signal (a wrong file, music on the
  right channel; 2.1 Vrms from the DAC) would go to about -1.3 and 4.6 V,
  past the pin's limits: about 0.1 mA through 10 kΩ (1 mA through 1 kΩ).
  The delay it adds is well under 1 µs.
- *COMP:* threshold half of VDD with about ±0.1 V of hysteresis. An
  external comparator only if that turns out too noisy.
- *Pin:* P0.02 is an analog input and free of the player UART
  (P0.06/P0.08). P0.29 (AIN5) and P0.31 (AIN7) would also do.
- *Without the DAC:* the ESP32 can make LTC on a spare GPIO (0-3.3 V),
  wired to P0.02 through the 10 kΩ only, with no capacitor or bias, and
  a common GND. That tests the capture and the decoder, not this circuit.

**LTC decoding.**
- SMPTE LTC is 80 bits per frame, biphase mark: the signal flips at every
  bit boundary, and flips again mid-bit for a 1. At 30 fps that's 2400
  bit/s, so up to 4800 edges/s.
- Edge times are captured by hardware (COMP → PPI → TIMER capture into a
  buffer) in native C, next to `nrf_radio`. **Not** Python pin interrupts:
  that would load the CPU and add deaf time (see
  [mesh_radio_design.md](../docs/mesh_radio_design.md)).
- The end of each frame's sync word (bits 64–79, `0x3FFD`) is the reference
  instant. Its timestamp is accurate to well under 1 ms, even though a
  frame lasts 33 ms.
- Position = frame timecode as ms, plus the time since that sync edge.
- The track's timecode should start at 00:00:00:00 at the show's zero, or
  the box is told the starting value with the track.
- **Reference code (step 4, done):** `audio_box/main/ltc.py` has
  `LtcEncoder` and `LtcDecoder` (24, 25 and 30 fps non-drop). The decoder
  takes edge times from a µs counter that may wrap, learns the bit length
  from the signal (follows ±3% speed), needs 2 frames in sequence to lock,
  and drops the lock on a gap. `audio_box/tools/make_ltc_track.py` makes
  test tracks: LTC on the right at -10 dBFS with ~25 µs edges, a click on
  the left at each cue. Through an emulated comparator on the generated
  48 kHz audio, the sync-word end comes out within 0.3 µs (5 µs with -40 dB
  noise and hysteresis). On the nRF the decoder will run in C next to the
  capture; `ltc.py` is the reference its tests compare against.

**Step 4 plan.**
1. *Done:* LTC encoder, decoder and test-track generator, with tests
   (`scripts/tests/test_ltc.py`).
2. *Done (not on hardware): ESP32 player firmware*
   (`audio_box/player/player_main.py`, audio-player 0.1.0, stock
   MicroPython on an ESP32 DevKit): tracks are `.wav` files (16-bit stereo,
   44.1 or 48 kHz; `001.wav` to `999.wav` are tracks 1 to 999, and since
   0.3.0 any other name is track 1000 + CRC-32 of the lower-case name mod
   64536, worked out the same way in the app) on an SPI SD card, copied by hand. `machine.I2S` to the
   PCM5102A in 4 KB writes (~21 ms) with a 16 KB DMA buffer (~85 ms), so a
   command waits at most one write. UART line protocol to the nRF (115200
   baud): `PING` → `PONG audio-player 0.1.0`; `LIST` → `TRACKS 7,8`;
   `LOAD n` → `OK LOAD n length_ms`; `PLAY n from_ms` → `OK PLAY n start_ms`
   (start_ms: the first sample comes out that long after, a DMA buffer
   of silence; the box holds from_ms until then)
   (restarting while playing is a jump); `STOP` → `OK STOP`; `STATUS` →
   `STATUS n pos_ms state length_ms`; failures `ERR LOAD|PLAY n
   nofile|format|range|busy|clash`, anything else `ERR ?`; `LINK 0|1`
   (controller heard, for the LED) gets no answer; `ENDED n` unasked at
   the end of a track. At the end the buffer is drained with silence so
   the last samples play; STOP and the end close I2S and mute the DAC
   (XSMT). The reported position (samples written minus the buffer) is
   within one write (~21 ms) of the DAC; the nRF only checks it against
   the LTC. Tests: `scripts/tests/test_audio_player.py` (12, a fake I2S
   that drains in real time; the LTC decoded from what the player outputs
   after `PLAY 7 1500` starts at 1500 ms ±1 ms; 10 of 10 mutations caught).
3. *Done (not on hardware): box player driver* (audio-box 0.2.0,
   `audio_box/main/player_link.py`, config `PLAYER = "uart"`; the default
   stays `"fake"`). `UartPlayer` has `FakePlayer`'s interface. LOAD asks
   the player (track length from its reply, so AUDIO_STATUS_RSP carries
   the real length); PLAY checks the range, then starts the box's clock
   when the player confirms (it starts the DAC right after it answers);
   PLAY of an unloaded track while another plays sends STOP, LOAD, PLAY;
   STOP stops the box at once whatever the player says. Commands wait up
   to 80 ms for the answer. Every 500 ms the box sends STATUS without
   waiting and checks the answer later: the player ending (or `ENDED`)
   ends the track; the player stopped, another track, more than 150 ms
   off the box's position, or 2 polls unanswered stop it (fail-stop: the box
   sends 4 `stopped` SHOW_TIME and goes quiet). Since audio-box 0.2.1 the
   box follows the player's clock: each STATUS corrects a quarter of the
   difference (taken at the middle of the round trip), slewed in at most
   10% of real time, so a player clock off by 1000 ppm leaves the box about
   8 ms behind (the ESP32-S3's I2S measured within 2 ppm of its own
   clock at 44.1 and 48 kHz over 60 s; the box's crystal and the
   ESP32's are tens of ppm apart at most). Until the native LTC
   capture, SHOW_TIME runs on the box's clock from PLAY: 1 ms behind the
   DAC in the tests (the UART latency). Tests:
   `scripts/tests/test_player_link.py` (14) runs the driver against the
   real player code through a fake UART; 11 of 11 mutations caught.
   UART: nice!nano P0.06 (TX) / P0.08 (RX) to the ESP32's GPIO16 / GPIO17.
4. *Native LTC capture* in the `nrf_radio` C module (new MicroPython
   image): comparator (COMP, or an external one into GPIOTE) → PPI →
   TIMER capture into a ring, and the decoder state machine in C, so
   Python gets frames, not edges. `nrf_radio.ltc_frame()` returns the
   latest (position_ms, µs since its sync edge). The box sends SHOW_TIME
   from that instead of the fake clock, and reports `level` from it.
5. *Bench test 4:* a generated track on the ESP32; the box decodes it;
   the left-channel click and a module output on two scope channels.

**Sending SHOW_TIME.** The position must match the moment the frame goes
out, the same way the bridge stamps the age of timed frames. The box reads
the position at a recorded `ticks_us` and adds the time from then until
the send.

**Box firmware.** `audio_box/main/audio_main.py` (audio-box 0.1.0, step 3),
built from the field module's parts (`module_link.py`, mesh, pairing, OTA,
INFO, settings) with no fire outputs, no ARM and no script engine. It sends
only SHOW_TIME and replies. Installed by `scripts/install/upload_audio_box.ps1`
with `audio_box/configs/audio_box.py`.
- **Clock (step 3):** a fake player on the box's own crystal. Every track
  id exists and is `FAKE_TRACK_MS` long (10 min), or only the ones in
  `FAKE_TRACKS`. The position is added up from short `ticks_us()` steps,
  so it is exact to the µs and survives `ticks_us()` wrapping (~18 min).
  Step 4 swaps this for the LTC decoder; nothing else changes.
- **SHOW_TIME:** sent at once on play, then every 250 ms, each message 3
  times 8–12 ms apart. Its mesh age counts from the moment the position was
  read, like the bridge's time code. When the track ends or is stopped, 4
  more messages carry `ended` or `stopped` (so modules stop at once instead
  of after 1.5 s of silence), then the box goes quiet.
- **Commands:**

  | Command | Box |
  |---|---|
  | AUDIO_LOAD | ACK; NACK_INVALID_VALUE for track 0 or an unknown track, NACK_BUSY while playing |
  | AUDIO_PLAY | Starts the track at `from_ms` (loading it first), or restarts it there if it's playing: that's a jump. NACK_INVALID_VALUE for a bad track or `from_ms` at or past the end |
  | AUDIO_STOP | Stops whatever is playing, whatever the track id, then ACKs (NACK_BAD_LENGTH after stopping if the length is wrong) |
  | AUDIO_STATUS_REQ | AUDIO_STATUS_RSP, 12 bytes; `level` is 0xFF (not measured) until step 4 |
  | DISARM, OUTPUT_STATUS_REQ | ACK, and "nothing armed": the app's Disarm all includes the box |
  | ARM, FIRE, SCRIPT_*, anything else unique | NACK_INVALID_VALUE |

- **DISCOVER:** device type 0x30 (field module 0x20, dummy 0x10), 0 cues.
- **Fail-stop:** a main loop error stops the music, so SHOW_TIME stops and
  the modules stop within 1.5 s.
- **App (step 5):** Arm all arms every discovered module, so it would fail
  on the box's NACK. The app must leave out device type 0x30 when arming.

## Safety

- **The box cannot start or fire anything.** Modules use SHOW_TIME only
  after a chase START from the bridge, and only while armed.
- **Only the named source counts**, checked by mesh origin. A second box,
  or one replaying old traffic, is ignored.
- **No catch-up bursts.** A forward jump skips cues, never fires them all at
  once.
- **No double firing.** A rewind never moves `next_index` back.
- **Two liveness checks:** bridge heartbeat (operator) and SHOW_TIME
  (music). Losing either stops the show.
- **Old modules.** The app refuses chase mode unless every target confirms
  it supports it (see Protocol).
- **What this doesn't fix.** Like every broadcast today, nothing proves a
  frame came from a real node. A node with the network id could send ARM
  or SHOW_TIME. This is no worse than today, but the box's firmware must
  never contain code that sends ARM, FIRE, SCRIPT_START or SCRIPT_STEP.

## Error budget

| Source | Size |
|---|---|
| LTC edge timestamp at the box | < 0.1 ms |
| Box: position read to radio send | corrected; leftover ~0.1 ms |
| Mesh age (holds, repeats, relays) | measured to µs, rounded to 1 ms |
| Module arrival stamp (`rx_us`) | < 0.1 ms |
| Module clock drift between messages (250 ms, 500 ppm) | 0.13 ms |
| Cue timing in the module loop (`wait_ms()`, GC pauses) | 1–5 ms (to measure) |
| Correction step (≤ 10 ms per message, halves the error) | settles within a few messages |

Expected total: a few ms, within the ±10 ms target. For comparison, sound
travels about 0.34 m per ms, so the music reaches someone 100 m away about
300 ms late.

## Testing

The simulator, the trace harnesses and the tests built on them were
removed on 2026-11-25; they are in git history up to `d6a428e`. Their results below are kept as a record.

1. **Simulator (done).** `audio_box/sim/sim_audio_node.py` is a simulated
   box (node kind `audio`) that plays a track on its own drifting clock
   and broadcasts SHOW_TIME through the real mesh code. The `audio_chase`
   scenario has the box beside the bridge, two modules near it and one 2
   hops out; the box clock runs 150 ppm fast. It checks: chase START is
   ACKed with ACK_CHASE, nothing fires before the music, cues follow the
   music (within 10 ms) and each other (within 5 ms), a forward jump skips
   the cue it passes, and the box going quiet stops every module.
   Result over 20 seeds: no failures; cues within 2.3 ms of the music
   (mean 1.1 ms), modules within 2.3 ms of each other.

       py -3 scripts/sim/mesh_sim.py --scenario audio_chase
2. **Unit tests (done).** `scripts/tests/test_module_chase.py` (20 tests)
   runs `ScriptEngine` on a fake clock that wraps during the test: lock,
   audio offset, ±500 ppm drift over a minute, forward and backward jumps,
   gentle correction and its step limit, pause, end, timecode loss,
   never-came, other sources and tracks, bridge heartbeat, disarm, STOP,
   refused STARTs, and the plain START unchanged. Breaking each rule in
   the engine one at a time (11 mutations) makes a test fail.
   `test_module_disarm.py` checks that SHOW_TIME doesn't keep the master
   link alive on the field and dummy firmware.
   **Bridge and app (done, step 2).** `test_usb_master_control.py`: the
   chase START and AUDIO_* commands pass the bridge with exact lengths and
   nothing else; chase START needs the ARM key and an armed module;
   AUDIO_STOP goes out without the app. `master_controller_test.dart`
   (11 chase tests; 12 of 12 rule-breaking mutations caught) runs
   `startChase()` against a fake bridge, modules and
   box: frame contents and order, refusals for old modules and old
   bridges, a plain-ACK module stopped, a NACK, track end with unfired
   cues counted and everything disarmed, a box that stops answering,
   stops the track or plays another track, and operator stop. The Dart
   builders match the Python ones byte for byte
   (`export_master_android_goldens.py`).
   **Box firmware (done, step 3).** `scripts/tests/test_audio_box.py` (17
   tests) runs `audio_main.py` on a fake µs clock that wraps during the
   tests: SHOW_TIME at once and every 250 ms, 3 copies each with the right
   age, position exact across the wrap, replay jumps, track end (4 `ended`
   messages, then quiet), stop (4 `stopped`, from any track id or a bad
   length), LOAD/PLAY refusals, status format, ARM/FIRE/script NACKs,
   DISARM and output status, INFO, main loop error, and a check that the
   source never builds ARM, FIRE, SCRIPT_START or SCRIPT_STEP. Breaking
   each rule one at a time (17 mutations) makes a test fail in 16; the
   17th (dropping the box's own "is it for me" check) changes nothing,
   because `module_link.py` already filters by target.
   Simulator scenario `audio_box` runs the real firmware: INFO, ARM
   refused, chase STARTs, AUDIO_PLAY, status while playing, a replay that
   skips the 4.5 s cue, the track end stopping every module, AUDIO_STOP,
   disarm (box included). Result over 60 seeds: 59 passed; in the other,
   the module 2 hops out started but its ACK to the chase START was lost
   on the way back (the bridge was busy each time a copy came), which the
   app would treat as a failed start and stop the show. Cues were within
   3.5 ms of the box (modules within 4.5 ms of each other). With the box's
   relaying turned off, 60 of 60 passed, so relaying stays on, as on the
   modules.

       py -3 scripts/sim/mesh_sim.py --scenario audio_box
3. **Bench, fake clock.**
   **3a, the box with the bridge (done 2026-11-24).**
   `scripts/bench/test_audio_box_bench.py` drives the box through the
   bridge with the box's own commands only (no ARM, FIRE or START). The
   old LCD dummy (COM18) runs the box firmware; the bridge (COM12) runs
   usb-master-0.4.7. 19 of 19 checks passed: discovered as type 0x30 with
   0 cues, INFO, DISARM and output status, LOAD (track 0 refused), PLAY,
   status within 150 ms of the PC clock over 10 s of reads (round trips
   included), the end of a track, STOP. SHOW_TIME on air, counted by the
   bridge's radio: 12.6 frames a second while playing against 1.2 idle
   (11.4 more; 4 messages × 3 copies is 12), and back to idle after the
   end and after STOP.

       py -3 scripts/bench/test_audio_box_bench.py --port COM12 --box-port COM18

   **3b, a module following it (done 2026-11-24, one module, two runs).**
   `scripts/bench/test_audio_box_follow.py`: the COM16 field module
   (field-module 0.3.3, all 24 cues read open: no igniters) armed through
   the bridge, a 6-cue chase show, a replay jump at ~3.4 s and AUDIO_STOP
   at ~7 s. Each FIRE print is timed against the box's `AUDIO play` print
   on the PC (both over USB). The test refuses to arm if any cue reads
   closed, and disarms and confirms at the end.
   - Both runs: ACK_CHASE, nothing before the music, the jump skipped the
     4.5 s cue (`SCRIPT CHASE jump -1553 ms`, `skip 1 cues`), the 9 s cue
     never fired, the module stopped on the box's `stopped`, then was
     disarmed and confirmed.
   - Run 3: 21 of 21. Cues -0.1, -3.7, -3.2 and +1.7 ms from the box; the
     module fired 0–2 ms past its own cue time.
   - Run 2: 18 of 21. The three cues before the jump were +11.8, +11.2 and
     +11.5 ms, past the 10 ms goal; the one after it +8.6 ms. The offset
     was the same for every cue, so it came from the lock (or the
     measurement), not the module's loop, but that run didn't record
     the module's own lateness, so it can't be split further.
   - (Run 1 stopped before the show: the bridge refuses script uploads
     while anything is armed, so the test now uploads, then arms.)
   - **10 shows on one key turn** (`--shows 10`, the module armed
     throughout): every show behaved (ACK_CHASE, jump skip, stop, final
     disarm confirmed), but no show had all 4 timed cues within 10 ms.
     Cues -10.6 to +15.4 ms from the box; per-show mean -2.0 to +10.5 ms;
     spread inside one show up to 21 ms. 16 of 138 checks failed, all of
     them cue timing.
   - **The measurement can't resolve 10 ms.** The box's own `AUDIO play`
     (jump) and `AUDIO stop` prints, compared with the positions the box
     printed, disagree by -8.3 to +9.2 ms: that much is USB print latency
     on the box side alone, and the module's prints have their own. So
     these numbers bound the error (within ~15 ms) but don't show whether
     it meets ±10 ms.
   - **The module did move its clock in steps of up to 12 ms** (`elapsed`
     past `event` in its own FIRE prints: 0–3 ms usually, 7–12 ms in 6 of
     40 cues). A FIRE print can't be late by more than the loop, so steps
     that size are most likely the gentle correction (half the error, at
     most 10 ms per message) reacting to single SHOW_TIME messages that
     looked 15–25 ms off. That points at jitter in the arrival or age
     stamp on real radios, which the simulator doesn't show.
   - **Note for the background-receive image (2026-11-23, only on the
     bridge so far):** it keeps packets in a ring while Python is busy,
     and `module_link.py` stamps `rx_us` when Python reads the packet, not
     when it arrived. A module on that image would stamp time code late by
     however long its loop was busy (the field LCD can take 27 ms). It
     needs a per-packet arrival time from the driver before modules get it.
   - **Module-side log (field-module 0.3.4, 10 more shows).** The module
     now keeps every SHOW_TIME it accepts (error against its clock before
     correcting, mesh age, handling delay; up to 48 a show) and prints them
     when the show stops. 258 messages: error median -4 ms, 5–95% -5 to -2,
     one outlier at +30 ms (then corrected over 4 messages); mesh age 5–51
     ms. So the radio stamps are steady to about ±2 ms. The 15–25 ms
     guess above was wrong: the 10–13 ms clock steps seen before are the
     module's loop, not the messages (it handled one message 38 ms after
     arrival, and fired the 0.5 s cue 10 ms past its own time in 3 of 10
     shows).
   - **COM16's clock runs 0.77% slow.** Its `ticks_us()` measured against
     the PC over 60 s: -7,749 ppm; the box (COM18, a nice!nano): +59 ppm.
     That explains the steady -4 ms: at 2 ms of drift per 250 ms message,
     halving the error each time settles at a 4 ms lag. Chase mode copes;
     a timed show (no SHOW_TIME) would drift 460 ms a minute on this
     board.
   - **Cause and fix (field 0.3.5).** COM16 (a Pro Micro nRF52840 clone)
     asks for its 32 kHz crystal like every board, but its 32 kHz clock
     runs from the internal RC oscillator (`LFCLKSTAT` source 0; COM18 and
     the bridge: source 1, crystal). Restarting it from the crystal by
     hand never completed in over a minute, so the crystal is missing or
     dead. `ticks_ms()`/`ticks_us()` count RTC1 on that clock. The module
     link now calibrates the RC oscillator against the 32 MHz crystal at
     boot and every 4 s when it finds it running (`LfrcCalibrator` in
     `nrf_module_common.py`, a hardware task); on boards with a working
     crystal it does nothing. COM16 then measured +389 ppm instead of
     -7,749 (+193 right after one calibration by hand).
   - **The USB-print timing** (cues +10 to +26 ms against the box's print)
     disagrees with the module's own log, and the box's two prints alone
     disagree by up to 14 ms. It isn't usable at this level.
   - **10 shows on field 0.3.5 (calibrated):** the module log's error went
     from a steady -4 ms to a median of 0: 270 messages, 5–95% within ±1
     ms, none past ±2 ms. The module fired 0–9 ms past its own cue time
     (its loop). The USB print timing still wandered (cues -11.9 to +14.8
     ms, box prints alone up to 11.6 ms), so the follow test now passes or
     fails on the module's log and only prints the USB numbers.
   - **Result:** a module follows the box to within about 2 ms by its own
     clock, plus its loop's 0–9 ms. What's left for an end-to-end number
     is a GPIO pulse on the box and a module output on a logic analyser.
     Check other field boards for the same crystal fault (they print
     `LFCLK on RC` at boot). Two modules at once (the original plan) need a second
     module; the old dummy is now the box.
4. **Bench, LTC.** Play a test track with LTC on the right channel and a
   click on the left at every cue. Record the click and a module output on
   two scope channels.
5. **A/B on the radio.** SHOW_TIME adds traffic, so rerun
   `reliable_ping_load.py` with and without it running.

## Build order

1. **Done (not on hardware):** module side: SHOW_TIME, chase START,
   correction and jump rules, timecode loss. Simulator and unit tests.
   Field module 0.3.3, dummy 0.2.3.
2. **Done (not on hardware):** bridge and app: bridge rules
   (usb-master-0.4.7), chase START and AUDIO_* builders, version checks,
   `MasterController.startChase()` and the run it drives (App behaviour).
   No screen uses it yet.
3. **Firmware done; box bench-tested with the bridge:** audio box firmware
   with a fake clock (audio-box 0.1.0), answering AUDIO_LOAD, AUDIO_PLAY,
   AUDIO_STOP and AUDIO_STATUS_REQ; bench test 3a. Still to do: bench
   tests 3b (modules following it) and 5.
4. **Started:** LTC reference encoder, decoder and test-track generator
   done. Next: the ESP32 + PCM5102A player firmware, the box's player
   driver, native LTC capture and decoder in `nrf_radio`, bench test 4
   (see Step 4 plan under Audio box).
5. App: track picker, box status, audio delay setting, jump and loss
   counts.

## Open questions

Decided in step 1, open to change:
- The audio offset is per show, in the START.
- After a pause, modules resume with the music.
- A backward jump holds until the music catches up; it doesn't stop the
  show.

Decided 2026-11-24:
- Player: ESP32 + PCM5102A DAC, WAV files on its SD card.

Decided 2026-12-17:
- LTC dropped for now. The player (ESP32 + PCM5102A) reports its exact
  sample position, which is what this design said could skip the
  decoder: the soak tests put it within 1 ppm of the clock and within
  1 ms of a straight line, and modules followed the box within -3 to
  +1 ms (5-95%), inside the ±10 ms target. The check LTC gave is covered
  instead by the player stopping itself when the gap between I2S writes
  reaches 80% of the DMA buffer (audio-player 0.3.1; the box then sees it
  stopped and stops the show), and the output delay by measuring it once
  (bench test 4). Not covered either way: the amplifier or a speaker
  failing. The music may use both channels. The LTC code, the input
  circuit and the plan below stay, if it comes back.

Still open:
- How does the box get tracks: SD card loaded by hand (the plan to start
  with), or uploaded over USB from the app?
