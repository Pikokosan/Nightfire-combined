# Field module settings, read once from nrf_node_config.py (the board's
# config) with a default for each. Values the app can change at run time
# (ids, channel, fire pulse, resistance calibration) are loaded from
# field_store in field_main.py instead.
#
# The field image bundles this file into one namespace with field_main.py,
# so its top-level names must not clash with the other bundled files.

from mesh import MESH_DEFAULT_MAX_HOPS, MESH_RADIO_ADDRESS

try:
    import nrf_node_config as node_config
except Exception:
    node_config = None


DEFAULT_NETWORK_ID = 0x04D2
DEFAULT_GROUP_ID = 0x0001
DEFAULT_CUE_COUNT = 24
DEFAULT_DEVICE_TYPE = 0x20

# Mesh radio (docs/mesh_radio_design.md). Pre-mesh firmware used 0x67676767.
RADIO_ADDRESS = getattr(node_config, "MESH_RADIO_ADDRESS", MESH_RADIO_ADDRESS)
MESH_MAX_HOPS = getattr(node_config, "MESH_MAX_HOPS", MESH_DEFAULT_MAX_HOPS)
MESH_RELAY_ENABLED = getattr(node_config, "MESH_RELAY_ENABLED", True)
RADIO_TX_POWER = 8
RADIO_RX_TIMEOUT_MS = getattr(node_config, "RADIO_RX_TIMEOUT_MS", 50)
RADIO_CCA_ENABLED = getattr(node_config, "RADIO_CCA_ENABLED", True)
RADIO_CCA_MS = getattr(node_config, "RADIO_CCA_MS", 2)
RADIO_CCA_BUSY_DBM = getattr(node_config, "RADIO_CCA_BUSY_DBM", -85)
RADIO_CCA_RETRIES = getattr(node_config, "RADIO_CCA_RETRIES", 4)
RADIO_CCA_BACKOFF_MIN_MS = getattr(node_config, "RADIO_CCA_BACKOFF_MIN_MS", 2)
RADIO_CCA_BACKOFF_MAX_MS = getattr(node_config, "RADIO_CCA_BACKOFF_MAX_MS", 10)

DISCOVER_BACKOFF_MIN_MS = 250
DISCOVER_BACKOFF_MAX_MS = 500
DISCOVER_RESPONSE_REPEATS = 3
DISCOVER_RESPONSE_GAP_MS = 35
SCRIPT_MAX_ENTRIES = 192
SCRIPT_HEARTBEAT_TIMEOUT_MS = 1500
SCRIPT_TIME_SYNC_VALID_MS = 10000
BATTERY_PACK_TYPE = getattr(node_config, "BATTERY_PACK_TYPE", "2S")
BATTERY_MV = getattr(node_config, "BATTERY_MV", 0)

CUE_COUNT = int(getattr(node_config, "CUE_COUNT", DEFAULT_CUE_COUNT))
if CUE_COUNT < 1:
    CUE_COUNT = 1
if CUE_COUNT > DEFAULT_CUE_COUNT:
    CUE_COUNT = DEFAULT_CUE_COUNT
DEVICE_TYPE = DEFAULT_DEVICE_TYPE

# Board-specific assignments come from nrf_node_config.py. The local
# MicroPython build addresses P0.nn as nn and P1.nn as 32 + nn.
BOARD_PINOUT = getattr(node_config, "BOARD_PINOUT", "legacy")
EXTERNAL_VCC_CONTROL_ENABLED = getattr(node_config, "EXTERNAL_VCC_CONTROL_ENABLED", True)
EXTERNAL_VCC_CONTROL_PIN = getattr(node_config, "EXTERNAL_VCC_CONTROL_PIN", 13)  # P0.13 board VCC control
EXTERNAL_VCC_ENABLE_VALUE = getattr(node_config, "EXTERNAL_VCC_ENABLE_VALUE", 1)
EXTERNAL_VCC_SETTLE_MS = getattr(node_config, "EXTERNAL_VCC_SETTLE_MS", 50)

PRE_TEST_PIN = getattr(node_config, "PRE_TEST_PIN", 9)
ARM_CONTROL_PIN = getattr(node_config, "ARM_CONTROL_PIN", None)
ARM_CONTROL_ACTIVE_VALUE = 1 if getattr(node_config, "ARM_CONTROL_ACTIVE_VALUE", 1) else 0
ARM_VOLTAGE_CHECK_ENABLED = bool(getattr(node_config, "ARM_VOLTAGE_CHECK_ENABLED", True))
ARM_VOLTAGE_CHECK_SETTLE_MS = int(getattr(node_config, "ARM_VOLTAGE_CHECK_SETTLE_MS", 50))
ARM_VOLTAGE_CHECK_MIN_MV = int(getattr(node_config, "ARM_VOLTAGE_CHECK_MIN_MV", 500))
ARM_VOLTAGE_CHECK_SAMPLES = int(getattr(node_config, "ARM_VOLTAGE_CHECK_SAMPLES", 16))
SAFE_LED_PIN = getattr(node_config, "SAFE_LED_PIN", 10)
ARM_LED_PIN = getattr(node_config, "ARM_LED_PIN", 11)
UP_BUTTON_PIN = getattr(node_config, "UP_BUTTON_PIN", 33)      # P1.01 bottom pad
DOWN_BUTTON_PIN = getattr(node_config, "DOWN_BUTTON_PIN", 34)  # P1.02 bottom pad
OK_FWD_BUTTON_PIN = getattr(node_config, "OK_FWD_BUTTON_PIN", getattr(node_config, "OK_BUTTON_PIN", None))
BACK_BUTTON_PIN = getattr(node_config, "BACK_BUTTON_PIN", None)
BUTTON_ACTIVE_VALUE = 1 if getattr(node_config, "BUTTON_ACTIVE_VALUE", 0) else 0
BUTTON_INTERNAL_PULL_UP = bool(getattr(node_config, "BUTTON_INTERNAL_PULL_UP", True))
BATT_CHECK_PIN = getattr(node_config, "BATT_CHECK_PIN", 29)    # P0.29 / D20 / AIN5
LCD_SDA_PIN = getattr(node_config, "LCD_SDA_PIN", 39)          # P1.07 bottom pad
LCD_SCL_PIN = getattr(node_config, "LCD_SCL_PIN", 35)          # P1.03 if LCD is fitted later
LCD_ENABLED = getattr(node_config, "LCD_ENABLED", True)
LCD_I2C_ID = getattr(node_config, "LCD_I2C_ID", 0)
LCD_I2C_FREQ = getattr(node_config, "LCD_I2C_FREQ", 100000)
LCD_ADDRESS = getattr(node_config, "LCD_ADDRESS", None)
LCD_MAPPING = getattr(node_config, "LCD_MAPPING", "upper")
LCD_COLS = getattr(node_config, "LCD_COLS", 16)
LCD_ROWS = getattr(node_config, "LCD_ROWS", 2)
LCD_REFRESH_MS = getattr(node_config, "LCD_REFRESH_MS", 350)
LCD_BUTTON_DEBOUNCE_MS = getattr(node_config, "LCD_BUTTON_DEBOUNCE_MS", 80)
LCD_CONTINUITY_PAGE_SIZE = getattr(node_config, "LCD_CONTINUITY_PAGE_SIZE", 8)
MASTER_LINK_TIMEOUT_MS = getattr(node_config, "MASTER_LINK_TIMEOUT_MS", 15000)


HC595_DATA_PIN = getattr(node_config, "HC595_DATA_PIN", 6)     # P0.06 / D1
HC595_CLOCK_PIN = getattr(node_config, "HC595_CLOCK_PIN", 8)   # P0.08 / D0
HC595_LATCH_PIN = getattr(node_config, "HC595_LATCH_PIN", 17)  # P0.17 / D2
HC595_OE_PIN = getattr(node_config, "HC595_OE_PIN", 20)        # P0.20 / D3
HC595_SRCLR_PIN = getattr(node_config, "HC595_SRCLR_PIN", 22)  # P0.22 / D4
HC595_Q7S_PIN = getattr(node_config, "HC595_Q7S_PIN", None)
HC595_CLOCK_DELAY_US = getattr(node_config, "HC595_CLOCK_DELAY_US", 1)
STARTUP_595_CHAIN_TEST_ENABLED = getattr(node_config, "STARTUP_595_CHAIN_TEST_ENABLED", False)
HC595_EXPECTED_CHAIN_BITS = getattr(node_config, "HC595_EXPECTED_CHAIN_BITS", 0)
HC595_CHAIN_TEST_MAX_BITS = getattr(node_config, "HC595_CHAIN_TEST_MAX_BITS", 64)

MUX_S0_PIN = getattr(node_config, "MUX_S0_PIN", 24)            # P0.24 / D5
MUX_S1_PIN = getattr(node_config, "MUX_S1_PIN", 32)            # P1.00 / D6
MUX_S2_PIN = getattr(node_config, "MUX_S2_PIN", 36)            # P1.04 / D8
MUX1_EN_PIN = getattr(node_config, "MUX1_EN_PIN", 38)          # P1.06 / D9
MUX2_EN_PIN = getattr(node_config, "MUX2_EN_PIN", 47)          # P1.15 / D18
MUX3_EN_PIN = getattr(node_config, "MUX3_EN_PIN", 45)          # P1.13 / D15
SENSE_SELECTED_ADC_PIN = getattr(node_config, "SENSE_SELECTED_ADC_PIN", 31)  # P0.31 / D21 / AIN7
MUX_SETTLE_US = getattr(node_config, "MUX_SETTLE_US", 750)
MEASUREMENT_METHOD = getattr(node_config, "MEASUREMENT_METHOD", "mux4051")
PRETEST_METHOD = MEASUREMENT_METHOD == "pretest_selected_cue_short_check"
SHORT_CHECK_PIN = getattr(node_config, "SHORT_CHECK_PIN", SENSE_SELECTED_ADC_PIN)
PRETEST_SETTLE_MS = getattr(node_config, "PRETEST_SETTLE_MS", 5)
PRETEST_OUTPUT_SETTLE_US = getattr(node_config, "PRETEST_OUTPUT_SETTLE_US", MUX_SETTLE_US)
PRETEST_ADC_SAMPLES = getattr(node_config, "PRETEST_ADC_SAMPLES", 8)
PRETEST_ADC_SAMPLE_DELAY_US = getattr(node_config, "PRETEST_ADC_SAMPLE_DELAY_US", 150)

# How long a fired cue output is held on, unless the app has saved another
# value (CMD_FIRE_PULSE, field_store.load_fire_pulse_ms).
CONFIG_FIRE_PULSE_MS = int(getattr(node_config, "FIRE_PULSE_MS", 5))
LOG_FIRE_EVENTS = getattr(node_config, "LOG_FIRE_EVENTS", False)
LOG_SCRIPT_EVENTS = getattr(node_config, "LOG_SCRIPT_EVENTS", False)
BATTERY_ADC_ENABLED = getattr(node_config, "BATTERY_ADC_ENABLED", True)
ADC_FULL_SCALE_MV = getattr(node_config, "ADC_FULL_SCALE_MV", 3300)
BATTERY_ADC_FULL_SCALE_MV = getattr(node_config, "BATTERY_ADC_FULL_SCALE_MV", 16800)
BATTERY_ADC_DIVIDER_RATIO = getattr(
    node_config,
    "BATTERY_ADC_DIVIDER_RATIO",
    float(ADC_FULL_SCALE_MV) / float(BATTERY_ADC_FULL_SCALE_MV),
)
CHANNEL_SENSE_DIVIDER_RATIO = getattr(node_config, "CHANNEL_SENSE_DIVIDER_RATIO", 22.0 / 122.0)
ADC_SAMPLES = getattr(node_config, "ADC_SAMPLES", 8)
ADC_SAMPLE_DELAY_US = getattr(node_config, "ADC_SAMPLE_DELAY_US", 150)
CHANNEL_OPEN_MAX_FRACTION = getattr(
    node_config,
    "CHANNEL_OPEN_MAX_FRACTION",
    getattr(node_config, "CHANNEL_FAULT_MAX_FRACTION", 0.05),
)
CHANNEL_SHORT_MIN_FRACTION = getattr(
    node_config,
    "CHANNEL_SHORT_MIN_FRACTION",
    getattr(node_config, "CHANNEL_NORMAL_MIN_FRACTION", getattr(node_config, "CHANNEL_OPEN_MIN_FRACTION", 0.80)),
)
CHANNEL_INVALID_IS_OPEN = getattr(node_config, "CHANNEL_INVALID_IS_OPEN", True)
CHANNEL_OPEN_MIN_FRACTION = getattr(node_config, "CHANNEL_OPEN_MIN_FRACTION", None)
RESISTANCE_CALIBRATION_POINTS = getattr(node_config, "RESISTANCE_CALIBRATION_POINTS", ())
RESISTANCE_SHORT_MAX_DECI_OHM = int(
    getattr(node_config, "RESISTANCE_SHORT_MAX_DECI_OHM", 0)
)
