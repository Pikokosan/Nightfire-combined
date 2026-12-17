# Cue firing: which cue outputs are on, and for how long. Each fired cue is
# held on for pulse_ms and then switched off by poll(). The checks that decide
# whether firing is allowed at all (armed, startup fault) stay in
# field_main.py; this only drives the outputs it is told to.
#
# The field image bundles this file into one namespace with field_main.py,
# so its top-level names must not clash with the other bundled files.

import time

from nfcp import ACK_OK, NACK_INTERNAL_ERROR


class CueOutputs:
    def __init__(self, driver, cue_count, pulse_ms, log_fire=False):
        self.driver = driver            # ShiftRegister74HC59524 or NullOutputs
        self.cue_count = cue_count
        self.pulse_ms = pulse_ms
        self.log_fire = log_fire
        self.mask = 0                   # cues on now
        self.deadlines = [0] * cue_count
        self.last_mask = 0              # last fired, for output status
        self.last_seq = 0
        self.last_ms = 0

    def clear(self):
        """Switch every cue off now."""
        self.mask = 0
        self.driver.clear()

    def fire(self, mask):
        """Switch the cues in mask on for pulse_ms. ACK_OK, or
        NACK_INTERNAL_ERROR (and every cue off) if the driver fails."""
        mask &= (1 << self.cue_count) - 1
        if not mask:
            return ACK_OK

        if self.log_fire:
            print("FIRE mask=0x%06X pulse=%dms" % (mask, self.pulse_ms))

        try:
            end_ms = time.ticks_add(time.ticks_ms(), self.pulse_ms)
            for i in range(self.cue_count):
                if mask & (1 << i):
                    self.deadlines[i] = end_ms
            self.mask |= mask
            self.driver.digitalWriteMask(self.mask)
            self.last_mask = mask
            self.last_seq = (self.last_seq + 1) & 0xFFFFFFFF
            self.last_ms = time.ticks_ms()
            return ACK_OK
        except Exception as e:
            self.clear()
            print("FIRE error:", e)
            return NACK_INTERNAL_ERROR

    def poll(self):
        """Switch off every cue whose hold time is over."""
        if not self.mask:
            return

        now = time.ticks_ms()
        old_mask = self.mask
        for i in range(self.cue_count):
            bit = 1 << i
            if self.mask & bit and time.ticks_diff(now, self.deadlines[i]) >= 0:
                self.mask &= ~bit

        if self.mask != old_mask:
            self.driver.digitalWriteMask(self.mask)

    def wait_ms(self, default_ms):
        """Cap a blocking radio wait so an active cue is switched off on time
        instead of being held for the whole receive timeout."""
        if not self.mask:
            return default_ms
        now = time.ticks_ms()
        wait = default_ms
        for i in range(self.cue_count):
            if self.mask & (1 << i):
                wait = min(wait, time.ticks_diff(self.deadlines[i], now))
        return wait if wait > 1 else 1
