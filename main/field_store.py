# The field module's saved settings: small files, each a magic header, the
# values and a CRC-16. A missing, short or corrupt file reads as "nothing
# saved", so the module falls back to its config.
#
# The field image bundles this file into one namespace with field_main.py,
# so its top-level names must not clash with the other bundled files.

from nfcp import crc16_ccitt
from field_measurement import ResistanceCalibration

RUNTIME_CONFIG_PATH = "field_runtime.bin"
RUNTIME_CONFIG_MAGIC = b"NFRT\x01"
RESISTANCE_CALIBRATION_PATH = "field_resistance_cal.bin"
RESISTANCE_CALIBRATION_MAGIC = b"NFRC\x01"
RESISTANCE_CALIBRATION_BANK_SIZE = 8
FIRE_PULSE_PATH = "field_fire_pulse.bin"
FIRE_PULSE_MAGIC = b"NFFP\x01"
FIRE_PULSE_MIN_MS = 1
FIRE_PULSE_MAX_MS = 2000


def load_crc_payload(path, magic):
    try:
        with open(path, "rb") as data_file:
            data = data_file.read()
        if len(data) < len(magic) + 2 or data[:len(magic)] != magic:
            return None
        if crc16_ccitt(data[:-2]) != int.from_bytes(data[-2:], "big"):
            return None
        return data[:-2]
    except Exception:
        return None


def save_crc_payload(path, payload):
    data = bytearray(payload)
    data += crc16_ccitt(data).to_bytes(2, "big")
    with open(path, "wb") as data_file:
        data_file.write(data)


def load_runtime_config():
    """(unique id, group, network, channel) saved by the app, or None."""
    payload = load_crc_payload(RUNTIME_CONFIG_PATH, RUNTIME_CONFIG_MAGIC)
    if payload is None or len(payload) != 14:
        return None
    return (
        int.from_bytes(payload[5:9], "big"),
        int.from_bytes(payload[9:11], "big"),
        int.from_bytes(payload[11:13], "big"),
        payload[13],
    )


def save_runtime_config_values(unique_id, group_id, network_id, channel):
    payload = bytearray(RUNTIME_CONFIG_MAGIC)
    payload += (unique_id & 0xFFFFFFFF).to_bytes(4, "big")
    payload += (group_id & 0xFFFF).to_bytes(2, "big")
    payload += (network_id & 0xFFFF).to_bytes(2, "big")
    payload.append(channel & 0xFF)
    save_crc_payload(RUNTIME_CONFIG_PATH, payload)


def load_resistance_calibration_banks(default=()):
    data = load_crc_payload(RESISTANCE_CALIBRATION_PATH, RESISTANCE_CALIBRATION_MAGIC)
    if data is None or len(data) < 6:
        return tuple(default or ())
    try:
        bank_count = int(data[5])
        index = 6
        banks = []
        for _ in range(bank_count):
            if index >= len(data):
                return tuple(default or ())
            point_count = int(data[index])
            index += 1
            points = []
            for _point in range(point_count):
                if index + 4 > len(data):
                    return tuple(default or ())
                adc_mv = int.from_bytes(data[index:index + 2], "big")
                deci_ohms = int.from_bytes(data[index + 2:index + 4], "big")
                points.append((adc_mv, deci_ohms))
                index += 4
            if points and not ResistanceCalibration(points).is_valid():
                return tuple(default or ())
            banks.append(tuple(points))
        if index != len(data):
            return tuple(default or ())
        return tuple(banks)
    except Exception:
        return tuple(default or ())


def save_resistance_calibration_banks(banks):
    payload = bytearray(RESISTANCE_CALIBRATION_MAGIC)
    payload.append(len(banks) & 0xFF)
    for bank in banks:
        points = tuple(bank or ())
        payload.append(len(points) & 0xFF)
        for adc_mv, deci_ohms in points:
            payload += (int(adc_mv) & 0xFFFF).to_bytes(2, "big")
            payload += (int(deci_ohms) & 0xFFFF).to_bytes(2, "big")
    save_crc_payload(RESISTANCE_CALIBRATION_PATH, payload)


def valid_fire_pulse_ms(value):
    return type(value) is int and FIRE_PULSE_MIN_MS <= value <= FIRE_PULSE_MAX_MS


def load_fire_pulse_ms(default):
    """The cue hold time saved by CMD_FIRE_PULSE, else the config value."""
    data = load_crc_payload(FIRE_PULSE_PATH, FIRE_PULSE_MAGIC)
    if data is not None and len(data) == len(FIRE_PULSE_MAGIC) + 2:
        value = int.from_bytes(data[-2:], "big")
        if valid_fire_pulse_ms(value):
            return value
    return default if valid_fire_pulse_ms(default) else 5


def save_fire_pulse_ms(value):
    save_crc_payload(FIRE_PULSE_PATH, FIRE_PULSE_MAGIC + value.to_bytes(2, "big"))
