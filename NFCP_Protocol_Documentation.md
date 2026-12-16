# NFCP Protocol Documentation

## Overview
The Network Firmware Control Protocol (NFCP) is a structured binary communication protocol designed for coordinating functions among multiple networked modules. Its core goal is to ensure reliable, stateful messaging by establishing strict rules for framing, addressing, and data integrity checks across various functional domains, such as Audio, Scripting, and Over-The-Air (OTA) updates.

---
**[VISUAL AID 1: Protocol Diagram]**
*Placeholder: This section should contain a flowchart illustrating the entire packet flow.*
**Description:** A visual diagram showing how any message starts with an `ESC` sequence, followed by an SOF marker (`SOF2_*`), then the payload (Length + Data), and finally ends with the 2-byte CRC.

## 1. Core Protocol Mechanics

### 1.1 Framing
Every NFCP packet must adhere to a specific byte structure:
**Frame Structure:** `ESC` $\to$ `SOF2_Marker` $\to$ **Payload** $\to$ **CRC16 (2 bytes)**

*   **Start-of-Frame (SOF) Markers:** These 2-byte markers (`0x55`, `0x47`, `0x78`, etc.) define the frame's intent and structure.
    *   `SOF_BROADCAST`: For messages intended for all modules.
    *   `SOF_GROUP`: For messages targeting a specific group ID within a network.
    *   `SOF_UNIQUE`: For direct, one-to-one communication with a unique target device on the network.
    *   `SOF_RESPONSE`: Used when module A replies to a request from module B.

### 1.2 Data Integrity & Escaping
*   **CRC Checksum:** The integrity of the message payload is guaranteed by an appended **CRC16-CCITT checksum**. This checksum covers everything *after* the SOF marker (Length + Payload). If the calculated CRC does not match the received bytes, the packet is discarded.
*   **Escaping (`_escape`):** To prevent control characters or data content from interfering with the protocol's structure, the specific byte `0xFF` must be escaped as the sequence **`ESC (0xFF) + 0xFE`**.

### 1.3 Addressing and Scope
The destination scope dictates which SOF marker is used:

*   **Broadcast:** Used for system-wide announcements (e.g., general ARM/DISARM commands). Addressee = All modules.
*   **Group:** Targets a module within a logically defined group ID (`SOF_GROUP`).
*   **Unique Target:** Targets a single, globally unique device address on the network (`SOF_UNIQUE`), ensuring high specificity for commands like setting parameters or requesting info from one peer.

---
**[VISUAL AID 2: Addressing Flowchart]**
*Placeholder: A chart demonstrating how a command (e.g., 'Disco') determines if it is broadcast, group-addressed, or unique.*

## 2. Functional Modules Breakdown

The protocol supports several specialized domains, each utilizing the core framing mechanism with dedicated commands:

### 2.1 System & Control Commands
These are fundamental lifecycle and diagnostic controls:
*   **Discovery:** `CMD_DISCOVER` (Broadcast) $\to$ `CMD_DISCOVER_RSP` (Response). Used to map out devices on the network.
*   **Keepalive:** `CMD_KEEPALIVE` (Broadcast/Unique). Used to maintain an active link and measure latency/throughput (`CMD_PING`).

### 2.2 Audio Playback Commands
This is a stateful sequence for media control:
1.  **Load:** A module uses `build_audio_load(target, track_id)` to register content.
2.  **Play:** The client sends `build_audio_play(...)` with the desired start time (`from_ms`) and target ID.
3.  **Status Check:** If unsure of the state, a request is made via `CMD_AUDIO_STATUS_REQ`.

*   **State Tracking:** The status response (`CMD_AUDIO_STATUS_RSP`) provides current operational data (e.g., playing/paused).

### 2.3 Scripting Commands
Used for running modular or interactive code:
*   **Setup:** `CMD_SCRIPT_LOAD` and `CMD_SCRIPT_START` are used to initiate execution on a target, optionally setting initial timing parameters.
*   **Runtime Control:**
    *   `CMD_SCRIPT_HEARTBEAT`: Periodic check-in (`build_script_heartbeat`) to confirm the script is still active.
    *   `CMD_SCRIPT_STEP`: Allows advancing execution in small, controlled steps (`build_script_step`), crucial for debugging or stepping through code logic.

### 2.4 Over-The-Air (OTA) Update
A multi-stage, unique-target process to update firmware:
1.  **Begin:** `CMD_OTA_UPDATE_BEGIN` is sent with metadata (Transfer ID, total Size, Checksum).
2.  **Write:** The module streams data in chunks using `CMD_OTA_UPDATE_WRITE`.
3.  **End/Abort:** Completion uses `CMD_OTA_UPDATE_END`, or the process can be terminated early via `CMD_OTA_UPDATE_ABORT`.

### 2.5 Resistance Calibration (Unique Only)
A specialized, multi-step procedure for hardware calibration:
*   Commands like `CMD_RESISTANCE_REQ` initiate a scan.
*   `CMD_SET_RESISTANCE_CAL` allows the master device to update calibrated parameters using specific ADC/DeciOhm pairs.

---
**[VISUAL AID 3: Command Flowchart]**
*Placeholder: A diagram illustrating the workflow for OTA updates or Script execution, showing sequential calls and data payloads.*