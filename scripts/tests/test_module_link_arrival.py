"""Arrival time of a packet that waited in the radio driver's receive ring
(main/module_link.py link_arrival_us). With background receive (nRF image
2026-11-23+) a packet can wait while the field loop is busy, and time code
(SHOW_TIME, TIME_SYNC, SCRIPT_START) must be anchored at when it came off
the air, not when Python got to it. Images from 2026-12-01 report that wait
as nrf_radio.rx_age_us().

Run: py -3 scripts/tests/test_module_link_arrival.py
"""
import sys
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "main"))

_clock = {"us": 5000000}
_TIME_NAMES = ("ticks_ms", "ticks_us", "ticks_add", "ticks_diff", "sleep_ms")
_saved_time = {}


class FakeRadio(types.ModuleType):
    def __init__(self):
        super().__init__("nrf_radio")
        self.age_us = 0

    def init(self, channel=None, tx_power=None, address=None):
        pass

    def send(self, payload, **_):
        return True

    def device_id32(self):
        return 0x52840001

    def last_rssi(self):
        return -50

    def rx_age_us(self):
        return self.age_us


radio = FakeRadio()


def setUpModule():
    for name in _TIME_NAMES:
        _saved_time[name] = getattr(time, name, None)
    time.ticks_ms = lambda: _clock["us"] // 1000
    time.ticks_us = lambda: _clock["us"]
    time.ticks_add = lambda a, b: a + b
    time.ticks_diff = lambda a, b: a - b
    time.sleep_ms = lambda ms: None
    sys.modules.setdefault("machine", types.ModuleType("machine"))
    sys.modules.setdefault("module_ota", types.ModuleType("module_ota"))
    sys.modules["nrf_radio"] = radio
    global module_link, mesh, nfcp
    import mesh
    import nfcp
    import module_link


def tearDownModule():
    for name, value in _saved_time.items():
        if value is None:
            delattr(time, name)
        else:
            setattr(time, name, value)


class Node:
    def ids(self):
        return 0x04D2, 3, 0x11223344, 90

    def armed(self):
        return False


class ArrivalTests(unittest.TestCase):
    def setUp(self):
        self.link = module_link.ModuleLink(Node(), 0x4E465752, 8, cca_enabled=False)
        self.got = []
        self.msg_id = 1

    def show_time(self, age_units=60):
        frame = nfcp.NFCP(node_id=0x01).build_show_time_broadcast(7, 123456, nfcp.SHOW_PLAYING)
        self.msg_id += 1
        return mesh.mesh_build(0x04D2, 0xA0D10B0C, self.msg_id, frame, age=age_units)

    def receive(self, payload):
        self.link.receive(payload, self.got.append)
        return self.got[-1]

    def test_arrival_is_when_it_came_off_the_air(self):
        radio.age_us = 23000            # waited 23 ms while a cue fired
        pkt = self.receive(self.show_time())
        self.assertEqual(pkt["rx_us"], _clock["us"] - 23000)
        self.assertEqual(pkt["mesh_age_us"], 6000)

    def test_no_wait_is_now(self):
        radio.age_us = 0
        pkt = self.receive(self.show_time())
        self.assertEqual(pkt["rx_us"], _clock["us"])

    def test_older_image_without_rx_age_us(self):
        saved = module_link._link_rx_age_us
        module_link._link_rx_age_us = None
        try:
            self.assertEqual(module_link.link_arrival_us(), _clock["us"])
        finally:
            module_link._link_rx_age_us = saved

    def test_relay_copy_ages_from_arrival(self):
        radio.age_us = 20000
        self.link.relay_enabled = True
        payload = self.show_time(age_units=60)
        self.receive(payload)
        relays = [r for r in self.link.relays.values() if r[3] is not None]
        self.assertEqual(len(relays), 1)
        t0_us, base_units, _ = relays[0][3]
        self.assertEqual(t0_us, _clock["us"] - 20000)
        self.assertEqual(base_units, 60)


if __name__ == "__main__":
    unittest.main()
