# Field module firmware: arming, firing and the command handlers.
#
# Split into (each bundled into field_main.mpy by build_field_mpy_bundle.py):
#   field_config.py      settings from nrf_node_config.py
#   field_store.py       settings the app saves (ids, fire pulse, calibration)
#   field_hw.py          pin, ADC and NFC-pin helpers
#   field_outputs.py     cue firing and hold times (CueOutputs)
#   field_resistance.py  continuity scans and calibration (ResistanceReader)
#
# Safety rules kept here: disarm() is the one way to SAFE; every ARM starts
# from SAFE; firing needs ARMED and no startup fault.

import time

import machine
import module_ota
import nrf_module_common
import nrf_radio
from analog_mux74hc4051 import HC4051Scanner
from field_config import *
from field_hw import NullOutputs, ReconfiguringADC, open_pin, release_nfc_pins, switch_external_vcc
from field_measurement import BatteryVoltageSensor, ChannelCalibration, ChannelClassifier, ChannelSenseSensor, PretestCueSenseSensor
from field_outputs import CueOutputs
from field_resistance import *
from field_store import *
from module_lcd import DebouncedButton, LcdMenu
from module_link import ModuleLink, encode_text_field
from module_script import ScriptEngine
from nfcp import *
from machine import I2C, Pin
from shift_register74hc595 import ShiftRegister74HC59524


APP_FIRMWARE_NAME = "field-module"
APP_FIRMWARE_VERSION = "0.3.8"


# --- Settings the app can change (saved by field_store) ----------------------

RUNTIME_CONFIG = load_runtime_config()


def get_default_unique_id():
    return nrf_module_common.get_default_unique_id(0x52840001)


RADIO_CHANNEL = RUNTIME_CONFIG[3] if RUNTIME_CONFIG else getattr(node_config, "RADIO_CHANNEL", 90)
CONFIG_UNIQUE_ID = RUNTIME_CONFIG[0] if RUNTIME_CONFIG else getattr(node_config, "UNIQUE_ID", 0)
GROUP_ID = RUNTIME_CONFIG[1] if RUNTIME_CONFIG else getattr(node_config, "GROUP_ID", DEFAULT_GROUP_ID)
UNIQUE_ID = (CONFIG_UNIQUE_ID & 0xFFFFFFFF) or get_default_unique_id()
NETWORK_ID = RUNTIME_CONFIG[2] if RUNTIME_CONFIG else getattr(node_config, "NETWORK_ID", DEFAULT_NETWORK_ID)
RESISTANCE_CALIBRATION_BANKS = load_resistance_calibration_banks()


# --- Module state --------------------------------------------------------------

ARMED = False
arm_check_error = ""
arm_check_mv = None
STARTUP_FAULT = False
STARTUP_FAULT_REASON = ""
STARTUP_595_CHAIN_RESULT = None

last_cont_status = CONT_STATUS_OK
last_cont_open_mask = None
last_cont_ms = 0


class FieldNode:
    """Firmware state and hooks used by the shared link, script and LCD code."""

    firmware_version = APP_FIRMWARE_VERSION
    can_scan = True

    def ids(self):
        return NETWORK_ID, GROUP_ID, UNIQUE_ID, RADIO_CHANNEL

    def armed(self):
        return ARMED

    def fire(self, mask):
        return fire_mask(mask)

    def fire_blocked(self):
        if STARTUP_FAULT:
            return NACK_INTERNAL_ERROR, "fault"
        if not ARMED:
            return NACK_REJECTED_ARMED, "disarmed"
        return None

    def stop_outputs(self):
        clear_fire_outputs()

    def info_payload(self):
        fault_text = " fault=%s" % STARTUP_FAULT_REASON if STARTUP_FAULT else ""
        return (
            encode_text_field(APP_FIRMWARE_NAME) +
            encode_text_field(APP_FIRMWARE_VERSION) +
            encode_text_field("nrf-radio-native") +
            encode_text_field(script.status_text(fault_text)) +
            encode_text_field("0x%08X" % (get_default_unique_id() & 0xFFFFFFFF)) +
            encode_text_field("0x%08X" % (CONFIG_UNIQUE_ID & 0xFFFFFFFF)) +
            encode_text_field(str(read_battery_mv())) +
            encode_text_field(BATTERY_PACK_TYPE)
        )

    def apply_setting(self, name, value):
        global GROUP_ID, NETWORK_ID, RADIO_CHANNEL, CONFIG_UNIQUE_ID, UNIQUE_ID

        previous = runtime_config_values()
        if name == "group":
            GROUP_ID = value
        elif name == "network":
            NETWORK_ID = value
        elif name == "channel":
            RADIO_CHANNEL = value
        elif name == "unique":
            CONFIG_UNIQUE_ID = value
            UNIQUE_ID = CONFIG_UNIQUE_ID or get_default_unique_id()
        return persist_runtime_change(previous)

    # LCD
    def status_text(self):
        if STARTUP_FAULT:
            return "FAULT"
        if ARMED:
            return "ARMED"
        return "SAFE"

    def battery_mv(self):
        try:
            return read_battery_mv()
        except Exception:
            return 0

    def cue_count(self):
        return CUE_COUNT

    def continuity(self):
        status = "OK" if last_cont_status == CONT_STATUS_OK else "WARN%02X" % last_cont_status
        return last_cont_open_mask, status

    def scan_continuity(self):
        try:
            unit, status, values = read_resistance_values()
            open_mask = open_mask_from_resistance(unit, values, RESISTANCE_SHORT_MAX_DECI_OHM)
            set_last_continuity(status, open_mask)
            print("LCD RES status=0x%02X open_mask=0x%06X" % (status, open_mask))
        except Exception as e:
            print("LCD continuity scan failed:", e)

    def alert_lines(self):
        if arm_check_error:
            measured = "--" if arm_check_mv is None else str(int(arm_check_mv))
            return "ARM CHECK FAILED", "%smV need %d" % (measured, ARM_VOLTAGE_CHECK_MIN_MV)
        return None


node = FieldNode()
link = ModuleLink(
    node,
    RADIO_ADDRESS,
    RADIO_TX_POWER,
    cca_enabled=RADIO_CCA_ENABLED,
    cca_ms=RADIO_CCA_MS,
    cca_busy_dbm=RADIO_CCA_BUSY_DBM,
    cca_retries=RADIO_CCA_RETRIES,
    cca_backoff_min_ms=RADIO_CCA_BACKOFF_MIN_MS,
    cca_backoff_max_ms=RADIO_CCA_BACKOFF_MAX_MS,
    max_hops=MESH_MAX_HOPS,
    relay_enabled=MESH_RELAY_ENABLED,
)
script = ScriptEngine(
    node,
    link,
    max_entries=SCRIPT_MAX_ENTRIES,
    heartbeat_timeout_ms=SCRIPT_HEARTBEAT_TIMEOUT_MS,
    sync_valid_ms=SCRIPT_TIME_SYNC_VALID_MS,
)
lcd = LcdMenu(
    node,
    link,
    script,
    cols=LCD_COLS,
    rows=LCD_ROWS,
    refresh_ms=LCD_REFRESH_MS,
    page_size=LCD_CONTINUITY_PAGE_SIZE,
    link_timeout_ms=MASTER_LINK_TIMEOUT_MS,
)


def record_startup_fault(reason):
    global STARTUP_FAULT, STARTUP_FAULT_REASON

    STARTUP_FAULT = True
    STARTUP_FAULT_REASON = str(reason or "startup fault")
    print("STARTUP FAULT:", STARTUP_FAULT_REASON)


def make_pin(pin_id, mode, pull=None, value=None, name="pin"):
    return open_pin(pin_id, mode, pull, value, name, record_startup_fault)


# --- Hardware --------------------------------------------------------------------

release_nfc_pins((ARM_CONTROL_PIN, BACK_BUTTON_PIN, OK_FWD_BUTTON_PIN, UP_BUTTON_PIN,
                  DOWN_BUTTON_PIN, SAFE_LED_PIN, ARM_LED_PIN, PRE_TEST_PIN),
                 record_startup_fault)

safe_led = make_pin(SAFE_LED_PIN, Pin.OUT, value=1, name="safe led")
arm_led = make_pin(ARM_LED_PIN, Pin.OUT, value=0, name="arm led")
pre_test = make_pin(PRE_TEST_PIN, Pin.OUT, value=0, name="pre-test")
arm_control = (
    make_pin(
        ARM_CONTROL_PIN,
        Pin.OUT,
        value=1 - ARM_CONTROL_ACTIVE_VALUE,
        name="arm control",
    )
    if ARM_CONTROL_PIN is not None else None
)
button_pull = Pin.PULL_UP if BUTTON_INTERNAL_PULL_UP else None
up_button = make_pin(UP_BUTTON_PIN, Pin.IN, button_pull, name="up button")
down_button = make_pin(DOWN_BUTTON_PIN, Pin.IN, button_pull, name="down button")
ok_fwd_button = make_pin(OK_FWD_BUTTON_PIN, Pin.IN, button_pull, name="ok/fwd button") if OK_FWD_BUTTON_PIN is not None else None
back_button = make_pin(BACK_BUTTON_PIN, Pin.IN, button_pull, name="back button") if BACK_BUTTON_PIN is not None else None

try:
    lcd_i2c = None
    if LCD_ENABLED:
        try:
            lcd_i2c = I2C(
                LCD_I2C_ID,
                sda=Pin(LCD_SDA_PIN),
                scl=Pin(LCD_SCL_PIN),
                freq=LCD_I2C_FREQ,
            )
        except TypeError:
            lcd_i2c = I2C(LCD_I2C_ID, sda=Pin(LCD_SDA_PIN), scl=Pin(LCD_SCL_PIN))
except Exception as e:
    lcd_i2c = None
    print("LCD I2C init skipped:", e)

try:
    battery_adc = ReconfiguringADC(BATT_CHECK_PIN) if BATTERY_ADC_ENABLED else None
except Exception as e:
    battery_adc = None
    print("Battery ADC init failed:", e)

try:
    sense_adc = ReconfiguringADC(SHORT_CHECK_PIN if PRETEST_METHOD else SENSE_SELECTED_ADC_PIN)
except Exception as e:
    sense_adc = None
    print("Channel sense ADC init failed:", e)


try:
    external_vcc = (
        switch_external_vcc(True, EXTERNAL_VCC_CONTROL_PIN, EXTERNAL_VCC_ENABLE_VALUE, EXTERNAL_VCC_SETTLE_MS)
        if EXTERNAL_VCC_CONTROL_ENABLED else None
    )
except Exception as e:
    external_vcc = None
    record_startup_fault("external VCC control init failed: " + str(e))

try:
    outputs = ShiftRegister74HC59524(
        data_pin=HC595_DATA_PIN,
        clock_pin=HC595_CLOCK_PIN,
        latch_pin=HC595_LATCH_PIN,
        oe_pin=HC595_OE_PIN,
        srclr_pin=HC595_SRCLR_PIN,
        q7s_pin=HC595_Q7S_PIN,
        bit_count=24,
        used_outputs=CUE_COUNT,
        clock_delay_us=HC595_CLOCK_DELAY_US,
    )
    outputs.begin(enable_outputs=False)
except Exception as e:
    outputs = NullOutputs("74HC595 init failed: " + str(e))
    record_startup_fault(outputs.reason)

cues = CueOutputs(outputs, CUE_COUNT, load_fire_pulse_ms(CONFIG_FIRE_PULSE_MS), LOG_FIRE_EVENTS)

scanner = None
if not PRETEST_METHOD:
    try:
        scanner = HC4051Scanner(
            s0_pin=MUX_S0_PIN,
            s1_pin=MUX_S1_PIN,
            s2_pin=MUX_S2_PIN,
            en_pins=(MUX1_EN_PIN, MUX2_EN_PIN, MUX3_EN_PIN),
            channel_count=CUE_COUNT,
            settle_us=MUX_SETTLE_US,
        )
    except Exception as e:
        scanner = None
        record_startup_fault("74HC4051 init failed: " + str(e))

battery_sensor = BatteryVoltageSensor(
    battery_adc,
    adc_full_scale_mv=ADC_FULL_SCALE_MV,
    divider_ratio=BATTERY_ADC_DIVIDER_RATIO,
    samples=ADC_SAMPLES,
    sample_delay_us=ADC_SAMPLE_DELAY_US,
)
if PRETEST_METHOD:
    channel_sensor = PretestCueSenseSensor(
        outputs,
        pre_test,
        sense_adc,
        adc_full_scale_mv=ADC_FULL_SCALE_MV,
        samples=PRETEST_ADC_SAMPLES,
        sample_delay_us=PRETEST_ADC_SAMPLE_DELAY_US,
        pretest_settle_ms=PRETEST_SETTLE_MS,
        output_settle_us=PRETEST_OUTPUT_SETTLE_US,
    )
else:
    channel_sensor = ChannelSenseSensor(
        scanner,
        sense_adc,
        ChannelCalibration(CHANNEL_SENSE_DIVIDER_RATIO),
        adc_full_scale_mv=ADC_FULL_SCALE_MV,
        samples=ADC_SAMPLES,
        sample_delay_us=ADC_SAMPLE_DELAY_US,
    )
resistance = ResistanceReader(
    battery_sensor,
    channel_sensor,
    ChannelClassifier(
        open_max_fraction=CHANNEL_OPEN_MAX_FRACTION,
        short_min_fraction=CHANNEL_SHORT_MIN_FRACTION,
        invalid_is_open=CHANNEL_INVALID_IS_OPEN,
        open_min_fraction=CHANNEL_OPEN_MIN_FRACTION,
    ),
    CUE_COUNT,
    RESISTANCE_CALIBRATION_POINTS,
    BATTERY_MV,
)


def set_last_continuity(status, open_mask):
    global last_cont_status, last_cont_open_mask, last_cont_ms

    last_cont_status = int(status or CONT_STATUS_OK)
    last_cont_open_mask = int(open_mask or 0) & ((1 << CUE_COUNT) - 1)
    last_cont_ms = time.ticks_ms()
    lcd.refresh()


def read_battery_mv():
    reading = battery_sensor.read()
    if reading.get("valid"):
        return int(reading.get("battery_mv") or 0)
    if BATTERY_MV:
        return int(BATTERY_MV or 0)
    return int(reading.get("battery_mv") or 0)


# --- Saved ids -------------------------------------------------------------------

def save_runtime_config():
    try:
        save_runtime_config_values(CONFIG_UNIQUE_ID, GROUP_ID, NETWORK_ID, RADIO_CHANNEL)
        return True
    except Exception as e:
        print("Runtime config save failed:", e)
        return False


def runtime_config_values():
    return CONFIG_UNIQUE_ID, GROUP_ID, NETWORK_ID, RADIO_CHANNEL


def persist_runtime_change(previous):
    global CONFIG_UNIQUE_ID, UNIQUE_ID, GROUP_ID, NETWORK_ID, RADIO_CHANNEL

    if save_runtime_config():
        return True
    CONFIG_UNIQUE_ID, GROUP_ID, NETWORK_ID, RADIO_CHANNEL = previous
    UNIQUE_ID = CONFIG_UNIQUE_ID or get_default_unique_id()
    return False


# --- Arming ------------------------------------------------------------------------

def set_armed_outputs(armed):
    if armed and STARTUP_FAULT:
        armed = False
    lcd.refresh()
    safe_led.value(0 if armed else 1)
    arm_led.value(1 if armed else 0)
    if arm_control is not None:
        arm_control.value(ARM_CONTROL_ACTIVE_VALUE if armed else 1 - ARM_CONTROL_ACTIVE_VALUE)
    if armed:
        outputs.clear()
        outputs.set_enabled(True)
    else:
        outputs.set_enabled(False)
        outputs.clear()


def read_short_check_mv():
    if sense_adc is None:
        return None

    sample_count = max(1, ARM_VOLTAGE_CHECK_SAMPLES)
    total = 0
    try:
        for index in range(sample_count):
            total += int(sense_adc.read_u16())
            if index + 1 < sample_count and ADC_SAMPLE_DELAY_US:
                time.sleep_us(ADC_SAMPLE_DELAY_US)
    except Exception as e:
        print("Arm voltage ADC failed:", e)
        return None

    average = total // sample_count
    return (average * ADC_FULL_SCALE_MV + 32767) // 65535


def check_arm_voltage():
    global arm_check_mv

    arm_check_mv = None
    if not ARM_VOLTAGE_CHECK_ENABLED:
        return True
    if arm_control is None or sense_adc is None:
        return False

    clear_fire_outputs()
    outputs.set_enabled(False)
    outputs.clear()
    pre_test.value(0)
    safe_led.value(1)
    arm_led.value(0)
    arm_control.value(ARM_CONTROL_ACTIVE_VALUE)
    if ARM_VOLTAGE_CHECK_SETTLE_MS:
        time.sleep_ms(ARM_VOLTAGE_CHECK_SETTLE_MS)

    arm_check_mv = read_short_check_mv()
    return arm_check_mv is not None and arm_check_mv >= ARM_VOLTAGE_CHECK_MIN_MV


def clear_fire_outputs():
    cues.clear()


def disarm(reason=None):
    """The one way to make the module safe, used by every disarm path
    (command, link loss, startup fault, arm check, main loop error): stop the
    script and every cue output, end any pre-test, then drive the output
    drivers, LEDs and arm control to SAFE."""
    global ARMED

    ARMED = False
    script.halt()
    pre_test.value(0)
    clear_fire_outputs()
    set_armed_outputs(False)
    if reason:
        print(reason)


def handle_arm(pkt):
    global ARMED, arm_check_error

    disarm()        # every arm starts from SAFE, even a re-arm
    if STARTUP_FAULT:
        link.nack(pkt, CMD_ARM, NACK_INTERNAL_ERROR)
        print("ARM rejected - startup fault:", STARTUP_FAULT_REASON)
        return

    if not check_arm_voltage():
        measured = "--" if arm_check_mv is None else str(int(arm_check_mv))
        arm_check_error = "arm voltage %smV" % measured
        disarm()    # the check left ARM_CONTROL on
        link.nack(pkt, CMD_ARM, NACK_INTERNAL_ERROR)
        print(
            "ARM rejected - SHORT_CHECK %smV below %dmV" %
            (measured, ARM_VOLTAGE_CHECK_MIN_MV)
        )
        return

    arm_check_error = ""
    ARMED = True
    set_armed_outputs(True)
    link.ack(pkt, CMD_ARM)
    print("ARMED - SHORT_CHECK %dmV" % int(arm_check_mv or 0))


def check_master_link_failsafe():
    if ARMED and link.master_link_lost(MASTER_LINK_TIMEOUT_MS):
        disarm("DISARMED - master link timeout")


# --- Startup self-tests ----------------------------------------------------------

def detect_output_chain(max_bits=64):
    result = outputs.detect_chain_bits(max_bits)
    if result.get("valid"):
        print(
            "595 chain q7s=P%s bits=%d registers=%d cue_slots=%d" %
            (
                "--" if HC595_Q7S_PIN is None else str(HC595_Q7S_PIN),
                result.get("chain_bits", 0),
                result.get("registers", 0),
                result.get("cue_slots", 0),
            )
        )
    else:
        print("595 chain detect failed:", result.get("error", ""))
    return result


def set_startup_fault(reason):
    record_startup_fault(reason)
    disarm()


def run_startup_self_tests():
    global STARTUP_FAULT, STARTUP_FAULT_REASON, STARTUP_595_CHAIN_RESULT

    if STARTUP_FAULT:
        print("Startup self-tests skipped due to existing fault:", STARTUP_FAULT_REASON)
        return False

    STARTUP_FAULT = False
    STARTUP_FAULT_REASON = ""
    STARTUP_595_CHAIN_RESULT = None

    if not STARTUP_595_CHAIN_TEST_ENABLED:
        print("Startup 595 chain test skipped.")
        return True

    expected_bits = int(HC595_EXPECTED_CHAIN_BITS or 0)
    result = detect_output_chain(HC595_CHAIN_TEST_MAX_BITS)
    STARTUP_595_CHAIN_RESULT = result

    if not result.get("valid"):
        set_startup_fault("595 chain no q7s feedback")
        return False

    chain_bits = int(result.get("chain_bits") or 0)
    if expected_bits and chain_bits != expected_bits:
        set_startup_fault("595 chain bits %d expected %d" % (chain_bits, expected_bits))
        return False

    print("Startup 595 chain test OK: bits=%d expected=%d" % (chain_bits, expected_bits))
    return True


# --- Firing ------------------------------------------------------------------------

def fire_mask(mask):
    if STARTUP_FAULT:
        clear_fire_outputs()
        return NACK_INTERNAL_ERROR
    return cues.fire(mask)


def handle_fire(pkt):
    data = pkt.get("data", b"")
    if not data or len(data) > 8:
        link.nack(pkt, CMD_FIRE, NACK_BAD_LENGTH)
        return
    if STARTUP_FAULT:
        link.nack(pkt, CMD_FIRE, NACK_INTERNAL_ERROR)
        return
    if not ARMED:
        link.nack(pkt, CMD_FIRE, NACK_REJECTED_ARMED)
        return

    mask = int.from_bytes(data, "big") & ((1 << CUE_COUNT) - 1)
    code = fire_mask(mask)
    if code == ACK_OK:
        link.ack(pkt, CMD_FIRE)
    else:
        link.nack(pkt, CMD_FIRE, code)


def handle_fire_pulse(pkt):
    """CMD_FIRE_PULSE: empty reads the cue hold time; two bytes (ms, big
    endian) set and save it. Both reply CMD_FIRE_PULSE_RSP with the value."""
    data = pkt.get("data", b"")
    if data:
        if len(data) != 2:
            link.nack(pkt, CMD_FIRE_PULSE, NACK_BAD_LENGTH)
            return
        if ARMED:
            link.nack(pkt, CMD_FIRE_PULSE, NACK_REJECTED_ARMED)
            return
        if script.running or cues.mask:
            link.nack(pkt, CMD_FIRE_PULSE, NACK_BUSY)
            return
        value = int.from_bytes(data, "big")
        if not valid_fire_pulse_ms(value):
            link.nack(pkt, CMD_FIRE_PULSE, NACK_INVALID_VALUE)
            return
        if value != cues.pulse_ms:
            try:
                save_fire_pulse_ms(value)
            except Exception as e:
                print("Fire pulse save failed:", e)
                link.nack(pkt, CMD_FIRE_PULSE, NACK_INTERNAL_ERROR)
                return
            cues.pulse_ms = value
            print("FIRE PULSE %dms" % value)
    link.respond(CMD_FIRE_PULSE_RSP, cues.pulse_ms.to_bytes(2, "big"))


def build_output_status_payload():
    flags = 0
    if ARMED:
        flags |= 0x01
    if script.running:
        flags |= 0x02
    if STARTUP_FAULT:
        flags |= 0x04
    try:
        if outputs.is_enabled():
            flags |= 0x08
    except Exception:
        pass
    age_ms = 0xFFFF
    if cues.last_seq:
        age_ms = max(0, min(0xFFFE, time.ticks_diff(time.ticks_ms(), cues.last_ms)))
    loaded = 0xFFFF if script.id_loaded is None else script.id_loaded & 0xFFFF
    return bytes((1, flags, CUE_COUNT & 0xFF)) + (
        (cues.mask & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big") +
        (cues.last_mask & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big") +
        (cues.last_seq & 0xFFFFFFFF).to_bytes(4, "big") +
        (age_ms & 0xFFFF).to_bytes(2, "big") +
        loaded.to_bytes(2, "big")
    )


# --- Resistance --------------------------------------------------------------------

def disable_measurement_frontend():
    if scanner is not None:
        scanner.disable_all()


def begin_resistance_measurement():
    if cues.mask or script.running:
        raise RuntimeError("resistance scan blocked while firing")

    restore_armed_outputs = bool(ARMED)
    if restore_armed_outputs:
        set_armed_outputs(False)
    return restore_armed_outputs


def end_resistance_measurement(restore_armed_outputs):
    disable_measurement_frontend()
    if restore_armed_outputs and ARMED:
        set_armed_outputs(True)


def read_resistance_values(force_raw_adc=False):
    if STARTUP_FAULT:
        raise RuntimeError("startup fault: " + STARTUP_FAULT_REASON)
    return resistance.read(
        RESISTANCE_CALIBRATION_BANKS,
        force_raw_adc,
        begin_resistance_measurement,
        end_resistance_measurement,
    )


def handle_resistance(pkt):
    if STARTUP_FAULT:
        link.nack(pkt, CMD_RESISTANCE_REQ, NACK_INTERNAL_ERROR)
        return

    try:
        data = pkt.get("data", b"")
        if len(data) > 1:
            link.nack(pkt, CMD_RESISTANCE_REQ, NACK_BAD_LENGTH)
            return
        force_raw_adc = bool(data and data[0] == RESISTANCE_REQUEST_RAW_ADC)
        unit, status, values = read_resistance_values(force_raw_adc)
        payload = build_resistance_payload(unit, status, values, CUE_COUNT)
        link.respond(CMD_RESISTANCE_RSP, payload)
        print("RES unit=%d status=0x%02X values=%s" % (unit, status, str(values)))
    except Exception as e:
        print("RES error:", e)
        link.nack(pkt, CMD_RESISTANCE_REQ, NACK_INTERNAL_ERROR)


def handle_set_resistance_calibration(pkt):
    global RESISTANCE_CALIBRATION_BANKS

    if ARMED:
        link.nack(pkt, CMD_SET_RESISTANCE_CAL, NACK_REJECTED_ARMED)
        return
    bank_index, points, error = parse_calibration_bank(pkt.get("data", b""), CUE_COUNT)
    if error is not None:
        link.nack(pkt, CMD_SET_RESISTANCE_CAL, error)
        return

    banks = list(RESISTANCE_CALIBRATION_BANKS or ())
    while len(banks) < resistance_bank_count(CUE_COUNT):
        banks.append(())
    banks[bank_index] = tuple(points)
    updated_banks = tuple(banks)
    try:
        save_resistance_calibration_banks(updated_banks)
    except Exception as e:
        print("Resistance calibration save failed:", e)
        link.nack(pkt, CMD_SET_RESISTANCE_CAL, NACK_INTERNAL_ERROR)
        return
    RESISTANCE_CALIBRATION_BANKS = updated_banks
    link.ack(pkt, CMD_SET_RESISTANCE_CAL)
    print("RES CAL bank=%d points=%s" % (bank_index + 1, str(points)))


# --- Commands and main loop ----------------------------------------------------------

def init_lcd_ui():
    if not LCD_ENABLED or lcd_i2c is None:
        return

    buttons = [
        ("up", DebouncedButton(up_button, LCD_BUTTON_DEBOUNCE_MS, BUTTON_ACTIVE_VALUE)),
        ("down", DebouncedButton(down_button, LCD_BUTTON_DEBOUNCE_MS, BUTTON_ACTIVE_VALUE)),
    ]
    if ok_fwd_button is not None:
        buttons.append(("ok", DebouncedButton(ok_fwd_button, LCD_BUTTON_DEBOUNCE_MS, BUTTON_ACTIVE_VALUE)))
    if back_button is not None:
        buttons.append(("back", DebouncedButton(back_button, LCD_BUTTON_DEBOUNCE_MS, BUTTON_ACTIVE_VALUE)))
    lcd.open(lcd_i2c, LCD_ADDRESS, LCD_MAPPING, "Nightfire Field", buttons)


def handle(pkt):
    lcd.refresh()
    cmd = pkt.get("cmd")
    data = pkt.get("data", b"")

    if cmd == CMD_DISCOVER:
        link.discover_reply(
            pkt,
            CUE_COUNT,
            DEVICE_TYPE,
            DISCOVER_BACKOFF_MIN_MS,
            DISCOVER_BACKOFF_MAX_MS,
            DISCOVER_RESPONSE_REPEATS,
            DISCOVER_RESPONSE_GAP_MS,
        )
    elif cmd == CMD_OUTPUT_STATUS_REQ:
        if link.is_for_me(pkt) and not data:
            link.respond(CMD_OUTPUT_STATUS_RSP, build_output_status_payload())
    elif cmd == CMD_ARM:
        handle_arm(pkt)
    elif cmd == CMD_DISARM:
        disarm()
        link.ack(pkt, CMD_DISARM)
        print("DISARMED")
    elif cmd == CMD_FIRE:
        handle_fire(pkt)
    elif cmd == CMD_RESISTANCE_REQ:
        if link.is_for_me(pkt):
            handle_resistance(pkt)
    elif cmd == CMD_SET_RESISTANCE_CAL:
        if link.is_for_me(pkt):
            handle_set_resistance_calibration(pkt)
    elif cmd == CMD_FIRE_PULSE:
        if link.is_for_me(pkt):
            handle_fire_pulse(pkt)
    elif not script.handle(pkt):
        link.handle_common(pkt)


def handle_radio_payload(payload):
    link.receive(payload, handle)


def print_startup_summary():
    print(
        "Nightfire nRF52840 field module board=%s uid=0x%08X group=0x%04X net=0x%04X channel=%d" %
        (BOARD_PINOUT, UNIQUE_ID, GROUP_ID, NETWORK_ID, RADIO_CHANNEL)
    )
    if STARTUP_FAULT:
        print("Startup status: FAULT %s" % STARTUP_FAULT_REASON)
    else:
        print("Startup status: OK")
    print(
        "74HC595 DATA=P%d CLOCK=P%d LATCH=P%d OE=P%d SRCLR=P%d Q7S=%s cues=%d" %
        (
            HC595_DATA_PIN,
            HC595_CLOCK_PIN,
            HC595_LATCH_PIN,
            HC595_OE_PIN,
            HC595_SRCLR_PIN,
            "--" if HC595_Q7S_PIN is None else "P%d" % HC595_Q7S_PIN,
            CUE_COUNT,
        )
    )
    if EXTERNAL_VCC_CONTROL_ENABLED:
        print(
            "External VCC control P%d value=%d settle=%dms" %
            (EXTERNAL_VCC_CONTROL_PIN, EXTERNAL_VCC_ENABLE_VALUE, EXTERNAL_VCC_SETTLE_MS)
        )
    if ARM_CONTROL_PIN is not None:
        print("Arm control P%d active=%d" % (ARM_CONTROL_PIN, ARM_CONTROL_ACTIVE_VALUE))
    if PRETEST_METHOD:
        print(
            "Pre-test measurement PRE_TEST=P%d SHORT_CHECK=P%d settle=%dms output_settle=%dus" %
            (PRE_TEST_PIN, SHORT_CHECK_PIN, PRETEST_SETTLE_MS, PRETEST_OUTPUT_SETTLE_US)
        )
    else:
        print(
            "74HC4051 S0=P%d S1=P%d S2=P%d EN=P%d/%d/%d SENSE=P%d" %
            (MUX_S0_PIN, MUX_S1_PIN, MUX_S2_PIN, MUX1_EN_PIN, MUX2_EN_PIN, MUX3_EN_PIN, SENSE_SELECTED_ADC_PIN)
        )
    print(
        "I2C LCD reserved SDA=P%d SCL=P%d available=%d" %
        (LCD_SDA_PIN, LCD_SCL_PIN, 1 if lcd_i2c else 0)
    )
    print(
        "Controls SAFE=P%d ARM_LED=P%d UP=P%d DOWN=P%d OK_FWD=%s BACK=%s BATT=P%d active=%d pullup=%d" %
        (
            SAFE_LED_PIN,
            ARM_LED_PIN,
            UP_BUTTON_PIN,
            DOWN_BUTTON_PIN,
            "--" if OK_FWD_BUTTON_PIN is None else "P%d" % OK_FWD_BUTTON_PIN,
            "--" if BACK_BUTTON_PIN is None else "P%d" % BACK_BUTTON_PIN,
            BATT_CHECK_PIN,
            BUTTON_ACTIVE_VALUE,
            1 if BUTTON_INTERNAL_PULL_UP else 0,
        )
    )
    print(
        "Radio node uid=0x%08X group=0x%04X net=0x%04X" %
        (UNIQUE_ID, GROUP_ID, NETWORK_ID)
    )


def setup():
    init_lcd_ui()
    set_armed_outputs(False)
    run_startup_self_tests()
    radio_ready = link.init_radio()
    # Holding UP at power-up starts pairing with a bridge.
    if DebouncedButton(up_button, LCD_BUTTON_DEBOUNCE_MS, BUTTON_ACTIVE_VALUE, irq=False).held_for(1000):
        radio_ready = link.start_pairing()
        lcd.show_pairing()
    print_startup_summary()
    return radio_ready


def main():
    radio_ready = setup()
    while True:
        try:
            module_ota.poll_timeout()
            cues.poll()
            script.run()
            check_master_link_failsafe()

            if not radio_ready:
                time.sleep_ms(250)
                radio_ready = link.init_radio()
                continue

            link.service()
            payload = nrf_radio.recv(cues.wait_ms(script.wait_ms(lcd.wait_ms(link.rx_timeout_ms(RADIO_RX_TIMEOUT_MS)))))
            if payload:
                handle_radio_payload(payload)
                cues.poll()
            lcd.service()
        except Exception as e:
            print("Field main loop error:", e)
            radio_ready = False
            disarm()
            time.sleep_ms(100)


try:
    service_file = open("field_service.flag", "r")
    service_file.close()
    field_service_mode = True
except OSError:
    field_service_mode = False

if not field_service_mode:
    main()
