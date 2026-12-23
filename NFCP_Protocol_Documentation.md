# NFCP protocol

NFCP is the command protocol between a Nightfire master (the USB bridge, for
the app) and the modules: field modules, dummies and the audio box. It is a
binary protocol of short frames with a CRC and an ACK or NACK for commands
to one module.

The code is the reference: `main/nfcp.py` builds and parses frames (the
bridge uses the smaller `main/nfcp_frame.py`). The handlers are in
`main/field_main.py`, `main/module_link.py`, `main/module_script.py`,
`main/module_ota.py` and `audio_box/main/audio_main.py`. This page was
checked against them on 2026-12-16 (field-module 0.3.7, nrf-dummy 0.2.7,
audio-box 0.2.5, usb-master-0.4.7).

All multi-byte numbers are **big-endian**. `u16(2)` below means an unsigned
16-bit number in 2 bytes.

## 1. Frames

```
ESC (FF) | SOF2 (1) | LEN (1) | payload (LEN bytes) | CRC16 (2)
                      \_____________ escaped _____________/
```

- **LEN** is the payload length before escaping, 0 to 255.
- **CRC16** is CCITT: polynomial `0x1021`, start value `0xFFFF`, over LEN and
  the payload before escaping. A frame with a wrong CRC is dropped without
  an answer. (Modules skip this check on radio frames unless
  `LINK_CHECK_NFCP_CRC` is set; the radio hardware has its own CRC.)
- **Escaping:** after SOF2, every `FF` byte (in LEN, payload or CRC) is sent as
  `FF FE`. `FF` and a SOF2 value therefore only ever start a frame, so a parser
  can pick up a new frame in the middle of a broken one. `FF` followed by
  any other byte is an error, and the frame is dropped.

### 1.1 Frame types

The second byte, SOF2, gives the frame type. The `SOF_*` values are the names
the code uses inside for the same types; they are never sent.

| Type | SOF2 on the wire | Internal `SOF_*` | Payload |
|---|---|---|---|
| Broadcast | `0xFD` | `0x55` | node_id(1) cmd(1) data |
| Group | `0xFC` | `0x47` | node_id(1) group(2) cmd(1) data |
| Unique | `0xFB` | `0x78` | node_id(1) uid(4) cmd(1) data |
| Response | `0xFA` | `0x6A` | uid(4) cmd(1) data |

- `node_id` is the sender's: `0x01` for a master.
- `uid` is the module's 32-bit unique id: the target in a unique frame, the
  sender in a response. `group` is the 16-bit group id.
- A response doesn't name who it is for.

### 1.2 Examples

| Frame | Bytes |
|---|---|
| DISARM, broadcast | `FF FD 02 01 11 93 DD` |
| FIRE cues 1 and 3, group 1 | `FF FC 05 01 00 01 20 05 86 33` |
| INFO_REQ to `0x12345678` | `FF FB 06 01 12 34 56 78 52 A4 A3` |
| Its ACK of a DISARM | `FF FA 07 12 34 56 78 50 11 00 F9 1E` |
| SET_GROUP to `0x00FF` (escaped `FF`) | `FF FB 08 01 12 34 56 78 31 00 FF FE FB 8F` |

### 1.3 Which command goes in which frame

- **Broadcast** takes only ARM, DISARM, DISCOVER, KEEPALIVE, PAIR,
  SCRIPT_START, SCRIPT_STOP, SCRIPT_HEARTBEAT, TIME_SYNC and SHOW_TIME. The
  parser drops any other broadcast, FIRE included.
- **Unique only** (the parser drops them in a group frame): the SET
  commands, CONTINUITY_REQ, RESISTANCE_REQ, OUTPUT_STATUS_REQ, FIRE_PULSE,
  INFO_REQ, all OTA commands, SCRIPT_CLEAR, SCRIPT_LOAD, SCRIPT_STEP and
  SCRIPT_HOLD. The
  parser doesn't check PING and the AUDIO commands, but modules only act
  on them in a unique frame.
- **Group** is used for FIRE.

### 1.4 Answers

Only a **unique** command gets an ACK or NACK. A broadcast or group command
gets none, so sending one doesn't prove that anything happened. Two
broadcasts do get a response of their own: DISCOVER (DISCOVER_RSP) and PAIR
(PAIR_RSP, in pairing mode).

ACK and NACK are responses with data `orig_cmd(1) code(1)`:

| Code | Name | Meaning |
|---|---|---|
| `0x00` | `ACK_OK` | Done |
| `0x01` | `NACK_REJECTED_ARMED` | Wrong arm state: a setting while armed, or a FIRE or START while **not** armed |
| `0x02` | `NACK_BAD_LENGTH` | Wrong data length |
| `0x03` | `NACK_INVALID_VALUE` | Value out of range, or an unknown script, transfer or track |
| `0x04` | `NACK_INTERNAL_ERROR` | Startup fault, failed save, failed arm check |
| `0x05` | `NACK_BUSY` | Script full, player playing, outputs in use |
| `0x06` | `ACK_CHASE` | In an ACK: SCRIPT_START taken, waiting for SHOW_TIME |

```mermaid
sequenceDiagram
    participant M as Master
    participant A as Module
    M->>A: Unique command
    alt accepted
        A-->>M: Response ACK (orig_cmd, 0x00)
    else refused
        A-->>M: Response NACK (orig_cmd, code)
    else a query
        A-->>M: Response with its own RSP command
    end
    M->>A: Broadcast command
    Note over M,A: No ACK
```

## 2. On the radio

NFCP frames travel inside a mesh packet, which does the relaying, the
duplicate check and the retries:

```
network_id(2) ctl(1) origin(4) msg_id(2) [relay(4)] [age(2)] | NFCP frame
```

- A module ignores packets from another `network_id`.
- SCRIPT_START, TIME_SYNC and SHOW_TIME are *timed*: `age` says how old the
  time in them is (100 µs units), and the receiver adds it.
- A retry of a unique request uses the same `msg_id`. The module sends its
  earlier answer again and doesn't run the command twice.

See [docs/mesh_radio_design.md](docs/mesh_radio_design.md).

## 3. Commands

B = broadcast, G = group, U = unique, R = response. "Armed" refusals are
`NACK_REJECTED_ARMED`.

### 3.1 Arm and fire

| Cmd | Name | Frames | Data | Notes |
|---|---|---|---|---|
| `0x10` | ARM | B, U | none | Goes to SAFE first, even if already armed. The field module then checks its arm voltage, and NACKs `INTERNAL_ERROR` if that fails. |
| `0x11` | DISARM | B, U | none | Also stops a running script and switches every cue off. |
| `0x20` | FIRE | G, U | cue mask(1-8) | Bit 0 is cue 1. The shortest mask that fits is sent. Needs the module armed. |
| `0x29` | FIRE_PULSE | U | none, or ms(2) | Reads or sets how long a fired cue stays on, 1-2000 ms. Setting is refused while armed, or while a script or a cue is on. |
| `0x2A` | FIRE_PULSE_RSP | R | ms(2) | The value now in use. Answers both forms. |

A module that has heard a master disarms itself after 15 s of silence
(`MASTER_LINK_TIMEOUT_MS`). SHOW_TIME doesn't count as hearing the master.

### 3.2 Discovery, status and settings

| Cmd | Name | Frames | Data | Notes |
|---|---|---|---|---|
| `0x40` | DISCOVER | B | none, or nonce(2) | Each module answers after a random 250-500 ms, 3 times. |
| `0x41` | DISCOVER_RSP | R | group(2) uid(4) cue_count(1) device_type(1) proto_ver(1) flags(1) [nonce(2)] | Device type: `0x10` dummy, `0x20` field module, `0x30` audio box. proto_ver is `0x20`, flags 0. |
| `0x52` | INFO_REQ | U | none | |
| `0x53` | INFO_RSP | R | 8 text fields, each length(1) + UTF-8 | App name, app version, radio version, status text, hardware uid, configured uid, battery mV, battery pack type. |
| `0x54` | KEEPALIVE | B | none, or master ms(4) | Keeps the master link alive. Never answered. |
| `0x7F` | PING | U | any | Answered by a PING response with the same data, or `AA` if it was empty. Used for latency and speed tests. |
| `0x27` | OUTPUT_STATUS_REQ | U | none | |
| `0x28` | OUTPUT_STATUS_RSP | R | 27 bytes, below | |
| `0x30` | SET_UNIQUE | U | uid(4) | 0 goes back to the chip's own id. The ACK comes from the old uid. |
| `0x31` | SET_GROUP | U | group(2) | |
| `0x32` | SET_NETWORK | U | network(2) | |
| `0x33` | SET_RADIO_CHANNEL | U | channel(1) | 0, or 74-100. Changes after the ACK is sent. |
| `0x34` | PAIR | B | network(2) channel(1) nonce(2) | See 3.3. |
| `0x35` | PAIR_RSP | R | network(2) channel(1) nonce(2) group(2) | |

The SET commands are refused while armed, and are saved.

**OUTPUT_STATUS_RSP:** version(1) = 1, flags(1), cue_count(1), cues on now
(8, mask), last fired mask(8), fire count(4), ms since the last fire(2,
`FFFF` = never), loaded script id(2, `FFFF` = none). Flags: `0x01` armed,
`0x02` script running, `0x04` startup fault, `0x08` output drivers enabled.

### 3.3 Pairing

A module in pairing mode listens on network `0x7A1B`, channel 80. The bridge
broadcasts PAIR there with its own network and channel. The module saves
them, answers PAIR_RSP, then moves to them. It ignores PAIR outside pairing
mode and while armed.

### 3.4 Continuity and resistance

| Cmd | Name | Frames | Data | Notes |
|---|---|---|---|---|
| `0x22` | CONTINUITY_REQ | U | none | Only the dummy answers. The field module ignores it: use RESISTANCE_REQ. |
| `0x23` | CONTINUITY_RSP | R | open mask(1-8) | One bit per cue, 1 = open; as many bytes as the cue count needs. `nfcp.py` can also build an older 4-byte form. |
| `0x24` | RESISTANCE_REQ | U | none, or mode(1) | Mode `01` asks for raw ADC millivolts. |
| `0x25` | RESISTANCE_RSP | R | version(1) = 1, unit(1), cue_count(1), status(1), value(2) per cue | Unit `01` = 0.1 ohm, `02` = ADC mV (also when the module isn't calibrated). Value `FFFF` = open, `FFFE` = invalid. Status `01` = battery reading invalid, `02` = an ADC reading invalid. |
| `0x26` | SET_RESISTANCE_CAL | U | version(1) = 1, bank(1), count(1), then adc_mv(2) deci_ohms(2) per point | Calibrates one bank of 8 cues, from bank 0. 2-8 points. Refused while armed. |

### 3.5 Scripts

A script is a list of cue times. It isn't code: each entry is event_ms(4) and
a cue mask(8), 12 bytes, and the module fires the mask at that time.

| Cmd | Name | Frames | Data | Notes |
|---|---|---|---|---|
| `0x70` | SCRIPT_CLEAR | U | script_id(2) | Empties the script and sets its id. |
| `0x71` | SCRIPT_LOAD | U | script_id(2) chunk(1) count(1) entries | **Adds** to the script if the id is the one loaded, otherwise clears first. At most 192 entries. The module only prints the chunk number. |
| `0x72` | SCRIPT_START | B, U | below | Needs the module armed and that script loaded. |
| `0x73` | SCRIPT_STOP | B, U | script_id(2) | Stops whatever script is running (the id isn't checked) and switches cues off. The module **stays armed** with the script loaded. |
| `0x74` | SCRIPT_HEARTBEAT | B, U | script_id(2) elapsed_ms(4) | Never answered. With none for 1.5 s the script stops. The module doesn't use elapsed_ms. |
| `0x75` | TIME_SYNC | B | master ms(4) | Sets the module's offset to the master's clock, for a timed START. Valid for 10 s. |
| `0x76` | SCRIPT_STEP | U | script_id(2) event_ms(4) | **Fires** every entry at exactly that event_ms. Needs the module armed. Never answered, even if refused. |
| `0x7E` | SCRIPT_HOLD | U | script_id(2) cue_mask(8) | Drops those cues from the loaded script so they can't fire. During a run, only cues it hasn't reached yet. Answered by a `0x7E` response: script_id(2) dropped_mask(8), every cue dropped since the script was loaded. Safe to repeat. Only loading the script again puts a cue back. NACKs `INVALID_VALUE` for another script. Field 0.3.9, dummy 0.2.8, bridge usb-master-0.4.8. |

**SCRIPT_START** has three forms:

| Form | Data |
|---|---|
| Plain, 8 bytes | script_id(2) delay_ms(2) offset_ms(4) |
| Timed, 12 bytes | the same, then start_master_ms(4) |
| Chase, 18 bytes | script_id(2) audio_offset_ms(2, signed) zeros(8) source_uid(4) track_id(2) |

- `offset_ms` starts part way in; earlier cues are skipped.
- A timed start uses `start_master_ms` if the module has a valid TIME_SYNC,
  otherwise `delay_ms`.
- A **chase** start is answered with `ACK_CHASE`, or an ACK with `ACK_OK` from
  firmware too old to know it, which runs on its own clock. The module then
  waits up to 10 s for SHOW_TIME from `source_uid` and fires on that position.
  It stops if SHOW_TIME says stopped or ended, or stays away for 1.5 s.

```mermaid
sequenceDiagram
    participant M as Master
    participant F as Field module
    M->>F: SCRIPT_CLEAR
    F-->>M: ACK
    loop each chunk
        M->>F: SCRIPT_LOAD
        F-->>M: ACK
    end
    M->>F: ARM
    F-->>M: ACK
    M->>F: TIME_SYNC (broadcast)
    M->>F: SCRIPT_START
    F-->>M: ACK
    loop while running
        M->>F: SCRIPT_HEARTBEAT
    end
    M->>F: SCRIPT_STOP, then DISARM
    F-->>M: ACKs
```

### 3.6 Audio box

| Cmd | Name | Frames | Data | Notes |
|---|---|---|---|---|
| `0x77` | SHOW_TIME | B | track_id(2) position_ms(4) state(1) | Sent by the **box**, every 250 ms while playing and 4 more times after a stop or the end; each is sent 3 times. |
| `0x79` | AUDIO_LOAD | U | track_id(2) | NACKs `BUSY` while playing. |
| `0x7A` | AUDIO_PLAY | U | track_id(2) from_ms(4) | Also jumps while playing. |
| `0x7B` | AUDIO_STOP | U | track_id(2) | Stops whatever is playing, even if the data is wrong. |
| `0x7C` | AUDIO_STATUS_REQ | U | none | |
| `0x7D` | AUDIO_STATUS_RSP | R | track_id(2) position_ms(4) state(1) level(1) length_ms(4) | Level `FF` = not measured, which is all the box sends today. |

State: 0 stopped, 1 playing, 2 paused, 3 ended. There is no pause command.

The box never arms or fires. It answers DISARM with an ACK, OUTPUT_STATUS_REQ
with "nothing armed", the common commands (PING, INFO, SET, OTA), and NACKs
`INVALID_VALUE` to any other unique command. See
[audio_box/design.md](audio_box/design.md).

### 3.7 OTA update

Copies one file at a time to a module.

| Cmd | Name | Frames | Data | Notes |
|---|---|---|---|---|
| `0x60` | OTA_UPDATE_BEGIN | U | transfer_id(2) size(4) checksum(4) path_len(1) path | Path at most 64 bytes, file at most 256 KB. Refused while armed. Written to `<path>.part`. |
| `0x61` | OTA_UPDATE_WRITE | U | transfer_id(2) offset(4) chunk | In order. A chunk already received is ACKed again. |
| `0x62` | OTA_UPDATE_END | U | transfer_id(2) | Checks size and checksum, then replaces the file. |
| `0x63` | OTA_UPDATE_ABORT | U | transfer_id(2) | Drops any transfer (the id isn't checked). |
| `0x64` | OTA_UPDATE_REBOOT | U | none | ACKs, then restarts. Refused while armed. |

The checksum is the sum of all the file's bytes, modulo 2^32, not a CRC. A
transfer with no chunk for 8 s is dropped.

```mermaid
sequenceDiagram
    participant M as Master
    participant A as Module (disarmed)
    loop each file
        M->>A: OTA_UPDATE_BEGIN
        A-->>M: ACK
        loop each chunk
            M->>A: OTA_UPDATE_WRITE
            A-->>M: ACK
        end
        M->>A: OTA_UPDATE_END
        A-->>M: ACK (size and checksum match)
    end
    M->>A: OTA_UPDATE_REBOOT
    A-->>M: ACK, then restarts
```

### 3.8 Answers

| Cmd | Name | Frames | Data |
|---|---|---|---|
| `0x50` | ACK | R | orig_cmd(1) code(1) |
| `0x51` | NACK | R | orig_cmd(1) code(1) |

## 4. What the USB bridge lets through

The bridge checks every frame from the app (`main/usb_master_control.py`) and
refuses what isn't on its list, whatever the module would do with it:

- **No group frames**, and no broadcast ARM or SCRIPT_START.
- ARM, FIRE, SCRIPT_START and SCRIPT_STEP need the ARM key on ARM. All but ARM
  also need a module this bridge armed.
- Settings, calibration, OTA (except ABORT) and script uploads are refused while
  anything may be armed.
- DISARM, SCRIPT_STOP and AUDIO_STOP always go through.
- SCRIPT_HOLD goes through while armed or running (usb-master-0.4.8+).
- Frames are at most 218 bytes. A SCRIPT_LOAD takes 1-3 entries, an
  OTA_UPDATE_WRITE a chunk of 1-80 bytes, a PING up to 16 bytes.
- SCRIPT_START must be the timed (12-byte) or chase (18-byte) form.
