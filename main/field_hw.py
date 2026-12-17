# Field module hardware helpers: pins and ADC inputs that fail safe, the NFC
# pin release, and the board VCC switch. field_main.py builds the actual pins.
#
# The field image bundles this file into one namespace with field_main.py,
# so its top-level names must not clash with the other bundled files.

import time

import machine
from machine import Pin


class NullOutputs:
    """Stands in for the 74HC595 driver when it fails to start: it never
    drives an output, and firing through it raises."""

    def __init__(self, reason):
        self.reason = str(reason or "outputs unavailable")

    def begin(self, enable_outputs=False):
        pass

    def set_enabled(self, enabled):
        pass

    def clear_storage(self):
        pass

    def clear(self):
        pass

    def digitalWriteMask(self, mask):
        raise RuntimeError(self.reason)

    def detect_chain_bits(self, max_bits=None):
        return {
            "valid": False,
            "chain_bits": 0,
            "registers": 0,
            "cue_slots": 0,
            "error": self.reason,
        }


class NullPin:
    def __init__(self, fallback=0):
        self._value = fallback

    def value(self, new_value=None):
        if new_value is None:
            return self._value
        self._value = 1 if new_value else 0
        return self._value


def open_pin(pin_id, mode, pull=None, value=None, name="pin", on_fault=None):
    """A Pin, or a NullPin and a reported fault if the pin can't be set up."""
    try:
        if pull is not None:
            return Pin(pin_id, mode, pull)
        if value is not None:
            return Pin(pin_id, mode, value=value)
        return Pin(pin_id, mode)
    except Exception as e:
        if on_fault is not None:
            on_fault("%s P%s init failed: %s" % (name, str(pin_id), str(e)))
        return NullPin(1 if mode == Pin.IN else 0)


def release_nfc_pins(pins, on_fault):
    """P0.09 and P0.10 are the NFC antenna pins: they work as GPIO only once
    UICR.NFCPINS bit 0 is cleared (the Pro Micro uses them for ARM_CONTROL
    and BACK). Clears it once, then restarts so the setting takes effect.
    Writing 0 to a UICR bit needs no erase; only a full chip erase sets it
    back."""
    if 9 not in pins and 10 not in pins:
        return
    try:
        from machine import mem32
    except ImportError:
        return
    uicr_nfcpins = 0x1000120C
    nvmc_ready = 0x4001E400
    nvmc_config = 0x4001E504
    if not mem32[uicr_nfcpins] & 1:
        return
    print("NFC pins: switching P0.09/P0.10 to GPIO, then restarting")
    try:
        mem32[nvmc_config] = 1          # write enable
        while not mem32[nvmc_ready]:
            pass
        mem32[uicr_nfcpins] = 0xFFFFFFFE
        while not mem32[nvmc_ready]:
            pass
    finally:
        mem32[nvmc_config] = 0          # read only
    if mem32[uicr_nfcpins] & 1:
        # Never restart in a loop: report it and carry on.
        on_fault("NFC pins still enabled; P0.09/P0.10 unusable")
        return
    time.sleep_ms(50)
    machine.reset()


class ReconfiguringADC:
    """Reselect an nRF SAADC input before every sample.

    The nRF MicroPython port shares SAADC configuration between ADC objects.
    Without reselection, alternating battery and continuity reads can return
    the value from whichever input was configured most recently.
    """

    def __init__(self, pin):
        self.pin = pin

    def read_u16(self):
        try:
            adc = machine.ADC(Pin(self.pin))
        except Exception:
            adc = machine.ADC(self.pin)
        return adc.read_u16()


def switch_external_vcc(enabled, pin_id, enable_value, settle_ms):
    """Drive the board VCC switch; waits settle_ms after switching it on."""
    value = enable_value if enabled else 1 - enable_value
    pin = Pin(pin_id, Pin.OUT, value=value)
    if enabled and settle_ms:
        time.sleep_ms(settle_ms)
    return pin
