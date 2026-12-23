"""The audio box's player driver (audio_box/main/player_link.py) against the
real ESP32 player code (audio_box/player/player_main.py), joined by a fake
UART on one fake clock. The ESP32 side's DAC drains in real time, so the
box's position can be compared with what the DAC is really playing.

Run: py -3 scripts/tests/test_player_link.py
"""
import os
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "audio_box" / "main"), str(ROOT / "audio_box" / "player"),
                str(ROOT / "audio_box" / "tools"), str(ROOT / "main")]
PERIOD = 1 << 30
CLOCK = {"us": PERIOD - 2000000}       # ticks wrap 2 s in

fake_time = types.ModuleType("time")
fake_time.ticks_us = lambda: CLOCK["us"] % PERIOD
fake_time.ticks_ms = lambda: (CLOCK["us"] // 1000) % PERIOD
fake_time.ticks_add = lambda a, b: (a + b) % PERIOD
fake_time.ticks_diff = lambda a, b: ((a - b + PERIOD // 2) % PERIOD) - PERIOD // 2
fake_time.sleep_ms = lambda ms: advance(ms)

saved = sys.modules.get("time")
sys.modules["time"] = fake_time
try:
    import player_link  # noqa: E402
    import nfcp  # noqa: E402
finally:
    sys.modules["time"] = saved
import player_main as pm  # noqa: E402
import make_ltc_track  # noqa: E402

ESP = None
# The player's start delay at 48 kHz: its DMA buffer of silence (OK PLAY n 85).
START_MS = pm.I2S_BUFFER_BYTES * 1000 // (48000 * 4)


def now_ms():
    return CLOCK["us"] / 1000.0


def advance(ms):
    for unused in range(int(ms)):
        CLOCK["us"] += 1000
        if ESP is not None:
            ESP.step()


class DrainingI2S:
    """Like the ESP32's I2S: a write takes the whole chunk at once and the
    firmware stays blocked in it (blocked()) until the DMA buffer has room
    for all of it again. ppm: the DAC's sample clock error. It starts with
    the DMA buffer full of silence, as the ESP32-S3 does (the soak test: the
    position starts 86 ms after PLAY at 48 kHz), so the first write blocks
    and the track's first sample comes out a buffer's length later."""

    def __init__(self, rate, ppm=0):
        self.rate = rate * (1 + ppm / 1e6)
        self.silence = pm.I2S_BUFFER_BYTES
        self.pending = self.silence
        self.played = 0            # bytes of the track out of the DAC
        self.closed = False
        self.carry = 0.0

    def drain_ms(self, ms):
        self.carry += ms * self.rate * 4 / 1000
        n = min(int(self.carry) // 4 * 4, self.pending)
        self.carry -= int(self.carry) // 4 * 4
        self.pending -= n
        quiet = min(n, self.silence)
        self.silence -= quiet
        self.played += n - quiet

    def blocked(self):
        return self.pending > pm.I2S_BUFFER_BYTES

    def write(self, buf):
        self.pending += len(buf)

    def deinit(self):
        self.closed = True


class FakeEsp32:
    """The player firmware's loop, one fake ms at a time. Bytes take 1 ms
    over the UART each way."""

    def __init__(self, track_dir):
        self.i2s = None
        self.player = pm.AudioPlayer(lambda name: open(os.path.join(track_dir, name), "rb"), self.make_i2s,
                                     clock=lambda: int(now_ms()), diff=lambda a, b: a - b)
        self.proto = pm.LineProtocol(self.player)
        self.inbox = []            # (deliver_ms, bytes) to the ESP32
        self.outbox = []           # (deliver_ms, bytes) to the box
        self.alive = True          # False: stops answering and playing (crash)
        self.feeding = True        # False: stops feeding the DAC (stall)
        self.commands = []
        self.ppm = 0               # the DAC's sample clock error
        self.wire_cut = False      # True: nothing crosses the UART either way
        self.watchdog_stops = []   # ms the player's watchdog stopped a track

    def make_i2s(self, rate):
        self.i2s = DrainingI2S(rate, self.ppm)
        return self.i2s

    def step(self):
        """One ms of the firmware's loop (player_main.main): answer the UART,
        then one service() (one chunk), which blocks while the buffer is full."""
        t = now_ms()
        if self.i2s is not None and not self.i2s.closed:
            self.i2s.drain_ms(1)
            if self.i2s.blocked():
                return
        if not self.alive:
            return
        for item in [i for i in self.inbox if i[0] <= t]:
            self.inbox.remove(item)
            for line in item[1].decode("latin-1").splitlines():
                if line.strip():
                    self.commands.append(line.strip())
            for reply in self.proto.feed(item[1]):
                self.outbox.append((t + 1, ("\n" + reply + "\n").encode()))
        while self.player.events:
            self.outbox.append((t + 1, ("\n" + self.player.events.pop(0) + "\n").encode()))
        if self.proto.watchdog():
            self.watchdog_stops.append(t)
        if self.feeding and self.player.state == pm.STATE_PLAYING:
            self.player.service()

    def dac_position_ms(self):
        # Track time: bytes out at the track's own (nominal) rate.
        return self.player.start_ms + self.i2s.played / (self.player.rate * 4 / 1000)


class BoxUart:
    def write(self, data):
        if not ESP.wire_cut:
            ESP.inbox.append((now_ms() + 1, bytes(data)))

    def arrived(self):
        if ESP.wire_cut:
            ESP.outbox.clear()
        return [i for i in ESP.outbox if i[0] <= now_ms()]

    def any(self):
        return len(self.arrived())

    def read(self):
        got = self.arrived()
        for item in got:
            ESP.outbox.remove(item)
        return b"".join(i[1] for i in got)


class LinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="link-")
        for track, seconds in ((7, 6.0), (8, 2.0)):
            left, right = make_ltc_track.build(seconds)
            make_ltc_track.write_wav(os.path.join(cls.dir, "%03d.wav" % track), left, right)

    def setUp(self):
        global ESP
        ESP = FakeEsp32(self.dir)
        self.link = player_link.UartPlayer(BoxUart(), sleep_ms=advance)
        self.saved = sys.modules.get("time")
        player_link.time = fake_time
        self.out = []
        player_link.print = lambda *a: self.out.append(" ".join(str(x) for x in a))

    def tearDown(self):
        del player_link.print

    def run_ms(self, ms):
        """The box loop: advance() every ms. Returns the ms advance() said True."""
        events = []
        for unused in range(int(ms)):
            advance(1)
            if self.link.advance(fake_time.ticks_us()):
                events.append(now_ms())
        return events


class LoadPlayTests(LinkTest):
    def test_load(self):
        self.assertEqual(self.link.load(7), nfcp.ACK_OK)
        self.assertEqual((self.link.track, self.link.length_ms), (7, 6000))
        self.assertEqual(self.link.load(3), nfcp.NACK_INVALID_VALUE)
        self.assertEqual(self.link.play(7, 0, fake_time.ticks_us()), nfcp.ACK_OK)
        self.assertEqual(self.link.load(8), nfcp.NACK_BUSY)

    def test_play_follows_the_dac(self):
        self.assertEqual(self.link.play(7, 1000, fake_time.ticks_us()), nfcp.ACK_OK)
        self.assertEqual(ESP.commands[-1], "PLAY 7 1000")
        for unused in range(6):
            self.run_ms(500)
            self.assertLess(abs(self.link.position_ms() - ESP.dac_position_ms()), 5)
        self.assertEqual(self.link.state, nfcp.SHOW_PLAYING)
        self.assertIsNone(self.link.fault)
        polls = ESP.commands.count("STATUS")
        self.assertGreaterEqual(polls, 5)            # one every 500 ms
        self.assertIsNotNone(self.link.player_pos)

    def test_position_holds_until_the_audio_starts(self):
        # The player answers OK PLAY 7 85: its first sample comes out 85 ms
        # later. The box holds from_ms until then (and audio_main sends the
        # first SHOW_TIME then), so it never runs ahead of the sound.
        self.assertEqual(self.link.play(7, 1000, fake_time.ticks_us()), nfcp.ACK_OK)
        self.assertEqual(self.link.start_wait_ms(), START_MS)
        self.run_ms(START_MS - 10)
        self.assertEqual(self.link.position_ms(), 1000)
        self.assertEqual(self.link.start_wait_ms(), 10)
        for unused in range(40):
            self.run_ms(50)
            self.assertEqual(self.link.start_wait_ms(), 0)
            self.assertLess(abs(self.link.position_ms() - ESP.dac_position_ms()), 3)
        self.assertEqual(self.link.trim_us, 0)               # nothing to correct

    def test_play_checks_range_without_asking_the_player(self):
        self.link.load(8)
        sent = len(ESP.commands)
        self.assertEqual(self.link.play(8, 2000, fake_time.ticks_us()), nfcp.NACK_INVALID_VALUE)
        self.assertEqual(len(ESP.commands), sent)

    def test_play_another_track_while_playing(self):
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(300)
        self.assertEqual(self.link.play(8, 500, fake_time.ticks_us()), nfcp.ACK_OK)
        self.assertEqual(ESP.commands[-3:], ["STOP", "LOAD 8", "PLAY 8 500"])
        self.assertEqual((self.link.track, self.link.length_ms), (8, 2000))
        self.run_ms(400)
        self.assertLess(abs(self.link.position_ms() - ESP.dac_position_ms()), 5)

    # What the S3 heard while the box reset on the bench (2026-12-01): no
    # newline, some of it printable, not UTF-8.
    JUNK = b"\x02\xe0\x8f\x00@j\xec\xff.\x80 \x00\x00\x00\x00"

    def test_junk_from_a_box_reset(self):
        # It sits in the player's line buffer; the box's first command still
        # gets through (before 0.2.2 it became "ERR ?" and LOAD failed).
        ESP.proto.feed(self.JUNK)
        self.assertEqual(self.link.load(7), nfcp.ACK_OK)
        self.assertEqual(ESP.commands[-1], "LOAD 7")

    def test_junk_from_a_player_reset(self):
        # Junk ahead of the player's reply and mid-play: neither raises (the
        # box's main loop would stop the show) nor loses the reply.
        ESP.outbox.append((now_ms(), self.JUNK))
        self.assertEqual(self.link.load(7), nfcp.ACK_OK)
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(1000)
        ESP.outbox.append((now_ms(), self.JUNK + b"\n" + self.JUNK))
        self.run_ms(2000)
        self.assertEqual(self.link.state, nfcp.SHOW_PLAYING)
        self.assertIsNone(self.link.fault)
        self.assertLess(abs(self.link.position_ms() - ESP.dac_position_ms()), 5)

    def test_player_not_answering_play(self):
        ESP.alive = False
        self.link.lengths[7] = 6000
        self.assertEqual(self.link.play(7, 0, fake_time.ticks_us()), nfcp.NACK_INTERNAL_ERROR)
        self.assertEqual(self.link.state, nfcp.SHOW_STOPPED)


class EndAndStopTests(LinkTest):
    def test_track_end(self):
        self.link.play(8, 1000, fake_time.ticks_us())
        events = self.run_ms(1500)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.link.state, nfcp.SHOW_ENDED)
        self.assertEqual(self.link.position_ms(), 2000)
        self.assertFalse(self.link.stopped_now)
        # ~1 s of audio, which started START_MS after the PLAY.
        self.assertLess(abs(events[0] - (now_ms() - 1500 + START_MS + 1000)), 20)

    def test_player_ending_early_ends_the_track(self):
        # The player knows best when the audio ran out (its ENDED, or a
        # STATUS saying ended), even before the box's clock gets there.
        for line in ("ENDED 7\n", "STATUS 7 3100 3 6000\n"):
            setUp = self.setUp
            setUp()
            self.link.play(7, 0, fake_time.ticks_us())
            self.run_ms(3000)
            ESP.outbox.append((now_ms(), line.encode()))
            events = self.run_ms(5)
            self.assertEqual(len(events), 1, line)
            self.assertEqual(self.link.state, nfcp.SHOW_ENDED, line)
            self.assertIsNone(self.link.fault)

    def test_player_busy_on_load(self):
        # The box thinks nothing plays, but the player is (started by hand
        # at its REPL, say; a box restart now stops it): its "busy" comes
        # back as NACK_BUSY.
        self.run_ms(5)                  # the box's STOP at start reaches it first
        ESP.player.play(7, 0)
        self.assertEqual(self.link.load(8), nfcp.NACK_BUSY)

    def test_box_restart_stops_the_player(self):
        # The box resets mid-play: the player plays on until the new box
        # (a new UartPlayer) tells it to stop.
        ESP.player.play(7, 0)
        self.link = player_link.UartPlayer(BoxUart(), sleep_ms=advance)
        self.run_ms(5)
        self.assertEqual(ESP.player.state, pm.STATE_STOPPED)
        self.assertEqual(self.link.load(8), nfcp.ACK_OK)
        self.assertEqual(self.link.play(8, 0, fake_time.ticks_us()), nfcp.ACK_OK)

    def test_stop(self):
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(800)
        self.assertTrue(self.link.stop(fake_time.ticks_us()))
        self.assertEqual(ESP.player.state, pm.STATE_STOPPED)
        self.assertTrue(ESP.i2s.closed)
        self.assertEqual(self.link.state, nfcp.SHOW_STOPPED)
        self.assertAlmostEqual(self.link.position_ms(), 800 - START_MS, delta=10)
        self.assertEqual(self.run_ms(500), [])

    def test_stop_with_a_dead_player_still_stops_the_box(self):
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(300)
        ESP.alive = False
        self.assertTrue(self.link.stop(fake_time.ticks_us()))
        self.assertEqual(self.link.state, nfcp.SHOW_STOPPED)


class ShowLinkTests(LinkTest):
    def links(self):
        return [c for c in ESP.commands if c.startswith("LINK")]

    def test_sent_on_change_and_every_2_s(self):
        for i in range(5000):
            self.link.show_link(i >= 1000)
            self.run_ms(1)
        self.assertEqual(self.links(), ["LINK 0", "LINK 1", "LINK 1"])
        self.assertTrue(ESP.proto.linked)

    def test_harmless_while_playing(self):
        self.assertEqual(self.link.play(8, 0, fake_time.ticks_us()), nfcp.ACK_OK)
        for i in range(1500):
            self.link.show_link(i % 100 < 50)
            self.run_ms(1)
        self.assertEqual(self.link.state, nfcp.SHOW_PLAYING)
        self.assertIsNone(self.link.fault)
        self.assertEqual(self.link.misses, 0)


class FaultTests(LinkTest):
    def test_player_stops_answering(self):
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(1000)
        died = now_ms()
        ESP.alive = False
        events = self.run_ms(2000)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.link.state, nfcp.SHOW_STOPPED)
        self.assertTrue(self.link.stopped_now or self.link.fault)
        self.assertEqual(self.link.fault, "not answering")
        self.assertLessEqual(events[0] - died, 1500)
        self.assertIn("AUDIO player fault: not answering", self.out)

    def test_player_stalls(self):
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(1000)
        stalled = now_ms()
        ESP.feeding = False                           # the DAC runs dry; STATUS still answers
        events = self.run_ms(1500)
        self.assertEqual(len(events), 1)
        self.assertTrue(self.link.fault.startswith("player -"), self.link.fault)
        # Off by more than 150 ms, seen at the next poll (every 500 ms).
        self.assertLessEqual(events[0] - stalled, 150 + 85 + 500 + 50)

    def test_player_says_stopped(self):
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(600)
        ESP.player.stop()                             # e.g. its own error path
        events = self.run_ms(700)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.link.fault, "player stopped")

    def test_no_false_alarms_over_a_whole_track(self):
        self.link.play(7, 0, fake_time.ticks_us())
        events = self.run_ms(6500)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.link.state, nfcp.SHOW_ENDED)
        self.assertIsNone(self.link.fault)
        self.assertEqual(ESP.watchdog_stops, [])

    def test_wire_cut(self):
        # The UART wire pulled mid-play: the box stops the show (its polls
        # go unanswered) and its STOP never arrives, so the player stops on
        # its own watchdog.
        self.link.play(7, 0, fake_time.ticks_us())
        self.run_ms(1200)
        cut = now_ms()
        ESP.wire_cut = True
        events = self.run_ms(3000)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.link.fault, "not answering")
        self.assertLessEqual(events[0] - cut, 1500)
        self.assertEqual(ESP.player.state, pm.STATE_STOPPED)
        self.assertEqual(len(ESP.watchdog_stops), 1)
        # The last poll the player heard came at most 500 ms before the cut.
        self.assertLessEqual(ESP.watchdog_stops[0] - cut, pm.LINK_TIMEOUT_MS + 5)
        self.assertGreater(ESP.watchdog_stops[0] - cut, pm.LINK_TIMEOUT_MS - 505)


class FollowTests(LinkTest):
    """The box follows the player's clock, not its own. Each STATUS (every
    500 ms) corrects a quarter of the difference, so a clock error leaves the
    box about 8 ms per 1000 ppm behind (well under 1 ms for real crystals)."""

    LONG = 9                   # an 80 s silent track

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rate, seconds = 48000, 80
        size = rate * 4 * seconds
        with open(os.path.join(cls.dir, "%03d.wav" % cls.LONG), "wb") as f:
            f.write(b"RIFF" + struct.pack("<I", 36 + size) + b"WAVEfmt " +
                    struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16) + b"data" + struct.pack("<I", size))
            f.write(bytes(size))

    def play_watching(self, track, ms, last_ms=2000):
        """Play track for ms; (positions each ms, worst |box - DAC| in the
        last last_ms while playing, events)."""
        self.link.load(track)
        self.link.play(track, 0, fake_time.ticks_us())
        seen, worst, events = [], 0, []
        for i in range(ms):
            events += self.run_ms(1)
            seen.append(self.link.position_ms())
            if i >= ms - last_ms and self.link.state == nfcp.SHOW_PLAYING:
                worst = max(worst, abs(self.link.position_ms() - ESP.dac_position_ms()))
        return seen, worst, events

    def assert_smooth(self, seen):
        steps = [b - a for a, b in zip(seen, seen[1:])]
        self.assertGreaterEqual(min(steps), 0)       # never backwards
        self.assertLessEqual(max(steps), 2)          # never jumps

    def test_slow_dac_clock_over_80_s(self):
        # 2000 ppm slow (real crystals: tens of ppm): on its own clock the box
        # would be 150 ms off after 75 s and stop the show.
        ESP.ppm = -2000
        seen, worst, events = self.play_watching(self.LONG, 79500, last_ms=60000)
        self.assertEqual(events, [])
        self.assertIsNone(self.link.fault)
        self.assertEqual(self.link.state, nfcp.SHOW_PLAYING)
        # Steady lag: 1 ms of drift per 500 ms poll, times the gain (8).
        self.assertLess(worst, 1.0 * player_link.PLAYER_FOLLOW_GAIN + 6)
        self.assert_smooth(seen)
        self.assertAlmostEqual(seen[-1], (79500 - START_MS) * (1 - 0.002), delta=15)

    def test_realistic_clocks_over_80_s(self):
        # 400 ppm: the box on a board running from its calibrated RC clock
        # (COM16 runs +389); crystals are tens of ppm.
        for ppm in (400, -400):
            self.setUp()
            ESP.ppm = ppm
            seen, worst, events = self.play_watching(self.LONG, 79500, last_ms=60000)
            self.assertIsNone(self.link.fault, ppm)
            self.assertLess(worst, 10, ppm)          # bench: 4-7 ms in the fake
            self.assert_smooth(seen)

    def test_fast_dac_clock_ends_with_the_player(self):
        ESP.ppm = 2000
        seen, worst, events = self.play_watching(7, 6300)
        self.assertIsNone(self.link.fault)
        self.assertEqual(self.link.state, nfcp.SHOW_ENDED)
        self.assertEqual(len(events), 1)
        end = int(events[0] - (now_ms() - 6300))
        self.assertAlmostEqual(end, START_MS + 6000 / 1.002, delta=30)
        self.assert_smooth(seen[:end - 1])
        self.assertLess(6000 - seen[end - 2], 30)    # little left to jump at the end

    def test_follows_what_the_player_reports(self):
        # A player whose estimate is a steady 60 ms behind its DAC (the S3
        # read 64 ms on the bench): the box goes with the player, slewing.
        real = ESP.player.position_ms
        ESP.player.position_ms = lambda: max(0, real() - 60) if ESP.player.state == pm.STATE_PLAYING else real()
        # At 1/8 a poll, 60 ms takes ~10 s to close to within 10.
        seen, worst, events = self.play_watching(self.LONG, 12000)
        self.assertIsNone(self.link.fault)
        self.assertAlmostEqual(self.link.position_ms(), ESP.dac_position_ms() - 60, delta=10)
        self.assert_smooth(seen)

    def test_slow_box_loop(self):
        # The real box waits up to 50 ms in recv() between loop passes, so a
        # STATUS can sit unread that long. Taken back to READ_MS after the
        # poll, that delay drops out. What the modules see, SHOW_TIME every
        # 250 ms, must step with real time: they lock onto it within 5 ms.
        import random
        rng = random.Random(1)
        self.link.play(7, 0, fake_time.ticks_us())
        offs, shows = [], []
        start = now_ms()
        next_show = start + START_MS
        while now_ms() - start < 5500:
            advance(rng.randint(1, 50))
            self.link.advance(fake_time.ticks_us())
            if now_ms() - start > 2500:
                offs.append(self.link.position_ms() - ESP.dac_position_ms())
            if now_ms() >= next_show:
                shows.append((now_ms(), self.link.position_ms()))
                next_show = now_ms() + 250
        self.assertIsNone(self.link.fault)
        self.assertEqual(ESP.watchdog_stops, [])       # slow polls still feed it
        mean = sum(offs) / len(offs)
        self.assertLess(abs(mean), 5, "box %+.1f ms from the DAC on average" % mean)
        steps = [(p2 - p1) - (t2 - t1) for (t1, p1), (t2, p2) in zip(shows, shows[1:])]
        self.assertLessEqual(max(abs(s) for s in steps), 3, steps)

    def test_drift_too_fast_to_follow_still_stops(self):
        ESP.ppm = -250000          # 25% slow, more than the 10% slew
        seen, worst, events = self.play_watching(7, 4000)
        self.assertEqual(len(events), 1)
        self.assertTrue(self.link.fault.startswith("player -"), self.link.fault)


if __name__ == "__main__":
    unittest.main()
