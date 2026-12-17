# Cue resistance (continuity) scans and their calibration. A scan reads every
# cue through the measurement front end and reports deci-ohms when a valid
# calibration is set, else the raw ADC millivolts.
#
# The field image bundles this file into one namespace with field_main.py,
# so its top-level names must not clash with the other bundled files.

from nfcp import (
    NACK_BAD_LENGTH,
    NACK_INVALID_VALUE,
    RESISTANCE_CALIBRATION_VERSION,
    RESISTANCE_PAYLOAD_VERSION,
    RESISTANCE_UNIT_ADC_MV,
    RESISTANCE_UNIT_DECI_OHM,
    RESISTANCE_VALUE_INVALID,
    RESISTANCE_VALUE_OPEN,
)
from field_measurement import ResistanceCalibration, STATE_OPEN
from field_store import RESISTANCE_CALIBRATION_BANK_SIZE

CONT_STATUS_OK = 0x00
CONT_STATUS_BATTERY_INVALID = 0x01
CONT_STATUS_ADC_INVALID = 0x02
CONT_STATUS_FAULT_DETECTED = 0x04


class ResistanceReader:
    def __init__(self, battery_sensor, channel_sensor, classifier, cue_count,
                 default_points, battery_fallback_mv):
        self.battery_sensor = battery_sensor
        self.channel_sensor = channel_sensor
        self.classifier = classifier
        self.cue_count = cue_count
        self.default_points = default_points or ()
        self.battery_fallback_mv = battery_fallback_mv

    def read(self, banks, force_raw_adc, begin, end):
        """(unit, status, values) for every cue. begin() is called before the
        first cue is measured and returns what end() gets afterwards, even
        when the scan fails."""
        battery = self.battery_sensor.read()
        battery_mv = battery.get("battery_mv")
        status = CONT_STATUS_OK
        if not battery.get("valid"):
            status |= CONT_STATUS_BATTERY_INVALID
            battery_mv = int(self.battery_fallback_mv or 0)

        default_calibration = ResistanceCalibration(self.default_points)
        calibrated = default_calibration.is_valid() and not force_raw_adc
        unit = RESISTANCE_UNIT_DECI_OHM if calibrated else RESISTANCE_UNIT_ADC_MV
        bank_calibrations = []
        if calibrated:
            for points in banks:
                calibration = ResistanceCalibration(points)
                bank_calibrations.append(
                    calibration if calibration.is_valid() else default_calibration
                )

        values = []
        restore = begin()
        try:
            for cue_index in range(self.cue_count):
                reading = self.channel_sensor.read_channel(cue_index + 1, battery_mv)
                state = self.classifier.classify(reading)
                if not reading.get("valid"):
                    status |= CONT_STATUS_ADC_INVALID
                    values.append(RESISTANCE_VALUE_INVALID)
                    continue
                if state == STATE_OPEN:
                    values.append(RESISTANCE_VALUE_OPEN)
                    continue

                value = reading.get("adc_mv")
                if calibrated:
                    bank_index = cue_index // RESISTANCE_CALIBRATION_BANK_SIZE
                    calibration = (
                        bank_calibrations[bank_index]
                        if bank_index < len(bank_calibrations)
                        else default_calibration
                    )
                    value = calibration.deci_ohms_from_adc_mv(value)

                if value is None:
                    values.append(RESISTANCE_VALUE_INVALID)
                else:
                    values.append(max(0, min(0xFFFD, int(value))))
        finally:
            end(restore)

        return unit, status, values


def build_resistance_payload(unit, status, values, cue_count):
    payload = bytearray((
        RESISTANCE_PAYLOAD_VERSION,
        int(unit) & 0xFF,
        cue_count & 0xFF,
        int(status) & 0xFF,
    ))
    for value in values:
        payload += (int(value) & 0xFFFF).to_bytes(2, "big")
    return bytes(payload)


def open_mask_from_resistance(unit, values, short_max_deci_ohm):
    """Cues that read open, invalid or (in deci-ohms) as a short."""
    open_mask = 0
    for index, value in enumerate(values):
        if value in (RESISTANCE_VALUE_OPEN, RESISTANCE_VALUE_INVALID):
            open_mask |= 1 << index
        elif (
            unit == RESISTANCE_UNIT_DECI_OHM and
            int(value) <= short_max_deci_ohm
        ):
            open_mask |= 1 << index
    return open_mask


def resistance_bank_count(cue_count):
    return (cue_count + RESISTANCE_CALIBRATION_BANK_SIZE - 1) // RESISTANCE_CALIBRATION_BANK_SIZE


def parse_calibration_bank(data, cue_count):
    """CMD_SET_RESISTANCE_CAL data: (bank index, sorted points, None), or
    (None, None, NACK code) if it is malformed or the points are invalid."""
    if len(data) < 3 or data[0] != RESISTANCE_CALIBRATION_VERSION:
        return None, None, NACK_BAD_LENGTH

    bank_index = int(data[1])
    point_count = int(data[2])
    if (
        bank_index >= resistance_bank_count(cue_count) or
        point_count < 2 or
        point_count > RESISTANCE_CALIBRATION_BANK_SIZE
    ):
        return None, None, NACK_INVALID_VALUE
    if len(data) != 3 + point_count * 4:
        return None, None, NACK_BAD_LENGTH

    points = []
    offset = 3
    for _ in range(point_count):
        adc_mv = int.from_bytes(data[offset:offset + 2], "big")
        deci_ohms = int.from_bytes(data[offset + 2:offset + 4], "big")
        points.append((adc_mv, deci_ohms))
        offset += 4

    points.sort(key=lambda point: point[0])
    if not ResistanceCalibration(points).is_valid():
        return None, None, NACK_INVALID_VALUE
    return bank_index, points, None
