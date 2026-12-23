"""ESP32 audio player (audio_box/player/player_main.py) on the PC.

A fake I2S drains its DMA buffer in real time on a fake clock and blocks a
write while the buffer is full, like machine.I2S. Tracks are real WAV files
from audio_box/tools/make_ltc_track.py, so the LTC in what the player
outputs can be decoded and checked against where it was told to play.

Run: py -3 scripts/tests/test_audio_player.py
"""
import contextlib
import io
import os
import struct
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "audio_box" / "player"), str(ROOT / "audio_box" / "main"),
                str(ROOT / "audio_box" / "tools"), str(ROOT / "scripts" / "tests")]
import player_main as pm  # noqa: E402
import make_ltc_track  # noqa: E402
import ltc  # noqa: E402
from test_ltc import crossings_us  # noqa: E402

CLOCK = {"ms": 0}
TRACK_S = 3.0
IDS = {"000.wav": 50928, "1234.wav": 33171, "finale song.wav": 35665, "été.wav": 29550}


class FakeI2S:
    """DMA buffer of `capacity` bytes, drained at rate*4 bytes a second."""

    instances = []

    def __init__(self, rate, capacity=pm.I2S_BUFFER_BYTES):
        self.rate = rate
        self.capacity = capacity
        self.buffered = 0
        self.out = bytearray()       # bytes that reached the DAC, in order
        self.pending = bytearray()
        self.closed = False
        self.carry = 0.0
        FakeI2S.instances.append(self)

    def drain(self, ms):
        self.carry += ms * self.rate * 4 / 1000
        n = int(self.carry) // 4 * 4
        self.carry -= n
        n = min(n, len(self.pending))
        self.out += self.pending[:n]
        del self.pending[:n]
        self.buffered = len(self.pending)

    def write(self, buf):
        assert not self.closed
        data = bytes(buf)
        while self.buffered + len(data) > self.capacity:
            advance(1)
        self.pending += data
        self.buffered = len(self.pending)
        return len(data)

    def deinit(self):
        self.closed = True


def advance(ms):
    CLOCK["ms"] += ms
    for i2s in FakeI2S.instances:
        if not i2s.closed:
            i2s.drain(ms)


def write_track(path, seconds=TRACK_S, rate=48000, fps=30, start_frame=0):
    left, right = make_ltc_track.build(seconds, rate=rate, fps=fps, start_frame=start_frame)
    make_ltc_track.write_wav(path, left, right, rate)


def write_bad(path, channels=1, bits=16, rate=48000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(bits // 8)
        w.setframerate(rate)
        w.writeframes(bytes(1000))


class PlayerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="player-")
        write_track(os.path.join(cls.dir, "007.wav"))
        write_track(os.path.join(cls.dir, "008.wav"), rate=44100, seconds=1.0)
        write_bad(os.path.join(cls.dir, "009.wav"), channels=1)
        write_bad(os.path.join(cls.dir, "010.wav"), bits=8)
        with open(os.path.join(cls.dir, "011.wav"), "wb") as f:
            f.write(b"not a wav at all")
        write_track(os.path.join(cls.dir, "Finale Song.WAV"), seconds=0.5)

    def setUp(self):
        FakeI2S.instances = []
        self.mutes = []
        self.player = pm.AudioPlayer(
            lambda name: open(os.path.join(self.dir, name), "rb"), FakeI2S,
            clock=lambda: CLOCK["ms"], diff=lambda a, b: a - b, mute=self.mutes.append,
            names=pm.index_tracks(os.listdir, self.dir))
        self.proto = pm.LineProtocol(self.player, lambda: sorted(self.player.names))

    def tearDown(self):
        self.player.close()

    def run_ms(self, ms):
        end = CLOCK["ms"] + ms
        while CLOCK["ms"] < end:
            if not self.player.service():
                advance(1)

    def ask(self, line):
        out = self.proto.feed((line + "\n").encode())
        self.assertEqual(len(out), 1, out)
        return out[0]

    def data_of(self, name):
        with open(os.path.join(self.dir, name), "rb") as f:
            rate, start, size = pm.wav_info(f)
            f.seek(start)
            return rate, f.read(size)

    def true_position_ms(self):
        i2s = FakeI2S.instances[-1]
        return self.player.start_ms + len(i2s.out) / (i2s.rate * 4 / 1000)


class WavTests(PlayerTest):
    def test_header(self):
        with open(os.path.join(self.dir, "007.wav"), "rb") as f:
            rate, start, size = pm.wav_info(f)
        self.assertEqual((rate, start, size), (48000, 44, int(TRACK_S * 48000) * 4))
        for name in ("009.wav", "010.wav", "011.wav"):
            with open(os.path.join(self.dir, name), "rb") as f:
                with self.assertRaises(pm.WavError):
                    pm.wav_info(f)

    def test_skips_other_chunks(self):
        path = os.path.join(self.dir, "012.wav")
        rate, data = self.data_of("007.wav")
        fmt = struct.pack("<HHIIHH", 1, 2, 48000, 192000, 4, 16)
        body = (b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"LIST" + struct.pack("<I", 5) + b"abcde\x00" +
                b"data" + struct.pack("<I", 4000) + data[:4000])
        with open(path, "wb") as f:
            f.write(b"RIFF" + struct.pack("<I", len(body)) + body)
        with open(path, "rb") as f:
            self.assertEqual(pm.wav_info(f), (48000, 12 + 8 + 16 + 8 + 6 + 8, 4000))
        os.remove(path)


class CommandTests(PlayerTest):
    def test_ping_list_load(self):
        self.assertEqual(self.ask("PING"), "PONG audio-player " + pm.APP_VERSION)
        self.assertEqual(self.ask("LIST"), "TRACKS 7,8,9,10,11,%d" % pm.track_id("finale song.wav"))
        self.assertEqual(self.ask("LOAD 7"), "OK LOAD 7 3000")
        self.assertEqual(self.ask("LOAD 8"), "OK LOAD 8 1000")
        self.assertEqual(self.ask("STATUS"), "STATUS 8 0 0 1000")
        self.assertEqual(self.ask("LOAD 3"), "ERR LOAD 3 nofile")
        self.assertEqual(self.ask("LOAD 9"), "ERR LOAD 9 format")
        self.assertEqual(self.ask("LOAD 11"), "ERR LOAD 11 format")
        self.assertEqual(self.ask("LOAD 0"), "ERR LOAD 0 range")

    def test_track_ids(self):
        # The app's test (test/show_audio_test.dart) has the same list.
        for name, track in (("007.wav", 7), ("7.WAV", 7), ("999.wav", 999), ("000.wav", IDS["000.wav"]),
                            ("1234.wav", IDS["1234.wav"]), ("Finale Song.WAV", IDS["finale song.wav"]),
                            ("finale song.wav", IDS["finale song.wav"]), ("été.wav", IDS["été.wav"]),
                            ("song.mp3", None), (".wav", None), ("song", None)):
            self.assertEqual(pm.track_id(name), track, name)

    def test_named_file(self):
        track = IDS["finale song.wav"]
        self.assertEqual(self.ask("LOAD %d" % track), "OK LOAD %d 500" % track)
        self.assertEqual(self.ask("PLAY %d 0" % track), "OK PLAY %d 85" % track)
        self.run_ms(800)
        self.assertEqual(self.ask("STATUS"), "STATUS %d 500 3 500" % track)
        self.assertEqual(self.ask("LOAD 5000"), "ERR LOAD 5000 nofile")
        self.assertEqual(self.ask("LOAD 65536"), "ERR LOAD 65536 range")

    def test_two_files_with_one_number_play_neither(self):
        names = pm.index_tracks(lambda root: ["7.wav", "007.wav", "._a.wav", "notes.txt", "8.wav"], "")
        self.assertEqual(names, {7: "", 8: "8.wav"})
        self.player.names = names
        self.assertEqual(self.ask("LOAD 7"), "ERR LOAD 7 clash")
        self.assertEqual(self.ask("PLAY 7 0"), "ERR PLAY 7 clash")

    def test_bad_lines(self):
        for line in ("HELLO", "PLAY 7", "PLAY x 0", "LOAD", "STOP now", ""):
            out = self.proto.feed((line + "\n").encode())
            self.assertEqual(out, [] if not line else ["ERR ?"], line)
        # A line split across reads, and two in one read.
        self.assertEqual(self.proto.feed(b"PI"), [])
        self.assertEqual(self.proto.feed(b"NG\nSTATUS\n"), ["PONG audio-player " + pm.APP_VERSION, "STATUS 0 0 0 0"])
        # 300 bytes without a newline can't be a command: dropped.
        self.assertEqual(self.proto.feed(b"x" * 300), [])
        self.assertEqual(self.proto.feed(b"\nPING\n"), ["PONG audio-player " + pm.APP_VERSION])
        # Junk from the box resetting (no newline, not UTF-8), then a command
        # framed as the box sends it ("\nPING\n"): the junk is its own line.
        self.assertEqual(self.proto.feed(b"\x02\xe0\x8f\x00@j\xec\xff.\x80 \x00"), [])
        self.assertEqual(self.proto.feed(b"\nPING\n"), ["ERR ?", "PONG audio-player " + pm.APP_VERSION])

    def test_play_refusals(self):
        self.assertEqual(self.ask("PLAY 7 3000"), "ERR PLAY 7 range")
        self.assertEqual(self.ask("PLAY 3 0"), "ERR PLAY 3 nofile")
        self.assertEqual(self.ask("PLAY 10 0"), "ERR PLAY 10 format")
        self.assertEqual(self.ask("PLAY 7 0"), "OK PLAY 7 85")
        self.assertEqual(self.ask("LOAD 8"), "ERR LOAD 8 busy")


class PlaybackTests(PlayerTest):
    def test_output_is_the_track_from_the_start(self):
        rate, data = self.data_of("007.wav")
        self.assertEqual(self.ask("PLAY 7 0"), "OK PLAY 7 85")
        self.run_ms(1000)
        out = FakeI2S.instances[-1].out
        self.assertGreater(len(out), 150000)
        self.assertEqual(bytes(out), data[:len(out)])
        self.assertEqual(self.mutes[-1], False)

    def test_play_from_seeks_and_the_ltc_agrees(self):
        rate, data = self.data_of("007.wav")
        self.assertEqual(self.ask("PLAY 7 1500"), "OK PLAY 7 85")
        self.run_ms(800)
        out = bytes(FakeI2S.instances[-1].out)
        skip = 1500 * 48 * 4
        self.assertEqual(out, data[skip:skip + len(out)])
        # The LTC in what came out: the first frame it decodes is ~1.5 s in.
        right = [struct.unpack_from("<h", out, i + 2)[0] / 32767 for i in range(0, len(out), 4)]
        d = ltc.LtcDecoder(30)
        first = None
        for e in crossings_us(right, 48000):
            f = d.feed(int(e))
            if f and first is None:
                first = f
        self.assertIsNotNone(first)
        pos, t_us = first
        # Position at the start of the output = frame position - its time in.
        self.assertAlmostEqual(pos - t_us / 1000, 1500, delta=1)

    def test_reported_position_follows_the_dac(self):
        self.ask("PLAY 7 200")
        errors = []
        for unused in range(25):
            self.run_ms(100)
            errors.append(self.player.position_ms() - self.true_position_ms())
        self.assertLess(max(abs(e) for e in errors[1:]), 25, errors)     # within one chunk
        track, pos, state, length = self.player.status()
        self.assertEqual((track, state, length), (7, pm.STATE_PLAYING, 3000))

    def test_track_end(self):
        self.ask("PLAY 7 2500")
        self.run_ms(400)
        self.assertEqual(self.player.state, pm.STATE_PLAYING)
        self.run_ms(300)                  # 500 ms of audio + the buffer's 85 ms
        self.assertEqual(self.ask("STATUS"), "STATUS 7 3000 3 3000")
        self.assertEqual(self.player.events, ["ENDED 7"])
        i2s = FakeI2S.instances[-1]
        self.assertTrue(i2s.closed)
        rate, data = self.data_of("007.wav")
        self.assertEqual(bytes(i2s.out[:500 * 192]), data[2500 * 192:])     # every sample played
        self.assertEqual(self.mutes[-1], True)

    def test_stop(self):
        self.ask("PLAY 7 0")
        self.run_ms(1000)
        self.assertEqual(self.ask("STOP"), "OK STOP")
        i2s = FakeI2S.instances[-1]
        self.assertTrue(i2s.closed)
        track, pos, state, length = self.player.status()
        self.assertEqual(state, pm.STATE_STOPPED)
        self.assertAlmostEqual(pos, 1000, delta=110)
        self.assertEqual(self.ask("STOP"), "OK STOP")       # safe to repeat
        self.assertEqual(self.player.status()[1], pos)
        self.assertEqual(self.mutes[-1], True)

    def test_play_again_jumps(self):
        self.ask("PLAY 7 0")
        self.run_ms(500)
        self.assertEqual(self.ask("PLAY 7 2000"), "OK PLAY 7 85")
        jumped = CLOCK["ms"]
        self.assertTrue(FakeI2S.instances[0].closed)
        self.run_ms(300)
        # The DAC starts on the new data at once.
        self.assertAlmostEqual(self.true_position_ms(), 2000 + CLOCK["ms"] - jumped, delta=2)
        self.assertAlmostEqual(self.player.position_ms(), self.true_position_ms(), delta=25)

    def run_with_watchdog(self, ms, poll=None, every=500):
        """The firmware's loop: service() and watchdog(), sending `poll`
        (a line, as the box would) every `every` ms. The ms the watchdog
        stopped the track, or None."""
        end = CLOCK["ms"] + ms
        next_poll = CLOCK["ms"] + every
        while CLOCK["ms"] < end:
            if poll is not None and CLOCK["ms"] >= next_poll:
                next_poll += every
                self.proto.feed(poll)
            if self.proto.watchdog():
                return CLOCK["ms"]
            if not self.player.service():
                advance(1)
        return None

    def test_stall_stops_the_player(self):
        self.ask("PLAY 7 0")
        self.run_ms(500)
        limit = self.player.stall_limit_ms()
        self.assertEqual(limit, 68)             # 0.8 of 85 ms at 48 kHz
        advance(limit + 5)                      # the loop stalls; the DAC drains
        self.player.service()
        self.assertEqual(self.player.state, pm.STATE_STOPPED)
        self.assertTrue(self.player.fault.startswith("stall"))
        self.assertTrue(self.ask("STATUS").endswith(" 0 %d" % int(TRACK_S * 1000)))
        self.assertTrue(FakeI2S.instances[-1].closed)
        self.assertEqual(self.mutes[-1], True)

    def test_short_gaps_are_fine(self):
        self.ask("PLAY 7 0")
        for unused in range(10):
            self.run_ms(200)
            advance(self.player.stall_limit_ms() - 5)
        self.assertEqual(self.player.state, pm.STATE_PLAYING)
        self.assertIsNone(self.player.fault)

    def test_play_after_a_stall_starts_clean(self):
        self.ask("PLAY 7 0")
        self.run_ms(300)
        advance(200)
        self.player.service()
        self.assertIsNotNone(self.player.fault)
        advance(1000)                           # long after: no stale write time
        self.assertTrue(self.ask("PLAY 7 0").startswith("OK PLAY"))
        self.assertIsNone(self.player.fault)
        self.run_ms(500)
        self.assertEqual(self.player.state, pm.STATE_PLAYING)

    def test_watchdog_quiet_while_the_box_polls(self):
        self.ask("PLAY 7 0")
        self.assertIsNone(self.run_with_watchdog(2800, poll=b"\nSTATUS\n"))
        self.assertEqual(self.player.state, pm.STATE_PLAYING)

    def test_watchdog_stops_when_the_box_goes_silent(self):
        # A pulled wire or a hung box: the box's polls stop.
        self.ask("PLAY 7 0")
        heard = CLOCK["ms"] + 500                           # the one poll
        self.run_with_watchdog(600, poll=b"\nSTATUS\n")
        stopped = self.run_with_watchdog(3000)
        self.assertIsNotNone(stopped)
        self.assertAlmostEqual(stopped - heard, pm.LINK_TIMEOUT_MS, delta=25)
        self.assertEqual(self.player.state, pm.STATE_STOPPED)
        self.assertTrue(FakeI2S.instances[-1].closed)
        self.assertEqual(self.mutes[-1], True)
        self.assertFalse(self.proto.watchdog())             # once is enough
        self.assertEqual(self.ask("PLAY 7 0"), "OK PLAY 7 85")  # and it plays again

    def test_watchdog_not_fed_by_junk(self):
        # Noise on a floating RX line isn't the box.
        self.ask("PLAY 7 0")
        self.assertIsNotNone(self.run_with_watchdog(2800, poll=b"\x02\xe0@j.\n"))

    def test_44k1(self):
        self.ask("PLAY 8 0")
        self.run_ms(1300)
        self.assertEqual(self.player.status()[1:3], (1000, pm.STATE_ENDED))


class StatusLedTests(PlayerTest):
    def setUp(self):
        super().setUp()
        self.colors = []
        self.led = pm.StatusLed(self.proto, self.colors.append)

    def look(self, ms, link=None):
        """Colours written over ms, with an optional LINK line every 2 s."""
        self.colors.clear()
        for i in range(ms // 10):
            if link and i % 200 == 0:
                self.assertEqual(self.proto.feed(link), [])     # no answer
            self.led.service()
            advance(10)
        return list(self.colors)

    def test_blue_until_the_box_speaks(self):
        self.assertEqual(self.look(3000), [pm.LED_NO_BOX])

    def test_green_while_linked_written_once(self):
        self.assertEqual(self.look(20000, b"\nLINK 1\n"), [pm.LED_LINKED])

    def test_blinks_red_when_the_controller_is_lost(self):
        self.look(100, b"LINK 1\n")
        got = self.look(4000, b"LINK 0\n")
        self.assertEqual(set(got), {pm.LED_LOST, pm.LED_OFF})
        self.assertTrue(7 <= len(got) <= 9, got)

    def test_blue_when_the_box_goes_silent(self):
        self.look(100, b"LINK 1\n")
        self.assertEqual(self.look(4500), [])
        self.assertEqual(self.look(1000), [pm.LED_NO_BOX])

    def test_link_does_not_hold_off_the_watchdog(self):
        self.ask("PLAY 7 0")
        for unused in range(25):
            self.proto.feed(b"LINK 1\n")
            self.run_ms(100)
        self.assertTrue(self.proto.watchdog())
        self.assertEqual(self.player.state, pm.STATE_STOPPED)

    def test_junk_is_not_a_link(self):
        for junk in (b"LINK\n", b"LINK 2\n", b"LINK 1 1\n", b"\xffLINK 1\n"):
            self.assertEqual(self.proto.feed(junk), ["ERR ?"], junk)
        self.assertIsNone(self.proto.linked)

    def test_a_broken_led_does_not_stop_anything(self):
        def broken(color):
            raise OSError("rmt")
        led = pm.StatusLed(self.proto, broken)
        with contextlib.redirect_stdout(io.StringIO()):
            led.service()
        led.service()
        pm.StatusLed(self.proto, None).service()


class BoardTests(unittest.TestCase):
    """The parts of Board that run without hardware, and the pin configs."""

    def test_no_sd_card_means_no_tracks(self):
        board = pm.Board(cfg=object())
        board.sd_error = "OSError(116)"
        board.flash_root = os.path.join(tempfile.mkdtemp(prefix="noflash-"), "tracks")
        self.assertFalse(board.use_flash())
        self.assertEqual(board.tracks(), [])
        player = pm.AudioPlayer(board.open_track, lambda rate: None, clock=lambda: 0, diff=lambda a, b: a - b)
        proto = pm.LineProtocol(player, board.tracks)
        self.assertEqual(proto.feed(b"LIST\nLOAD 7\nPLAY 7 0\nSTATUS\n"),
                         ["TRACKS ", "ERR LOAD 7 nofile", "ERR PLAY 7 nofile", "STATUS 0 0 0 0"])

    def test_no_sd_card_plays_tracks_from_flash(self):
        # A /tracks folder on the flash stands in for the card (bench tests).
        board = pm.Board(cfg=object())
        board.sd_error = "OSError(116)"
        board.flash_root = tempfile.mkdtemp(prefix="flash-")
        write_track(os.path.join(board.flash_root, "007.wav"), seconds=0.1)
        self.assertTrue(board.use_flash())
        self.assertEqual(board.tracks(), [7])
        player = pm.AudioPlayer(board.open_track, lambda rate: None, clock=lambda: 0, diff=lambda a, b: a - b,
                                names=board.names)
        proto = pm.LineProtocol(player, board.tracks)
        self.assertEqual(proto.feed(b"LIST\nLOAD 7\n"), ["TRACKS 7", "OK LOAD 7 100"])
        # A file added since the start is found after LIST.
        write_track(os.path.join(board.flash_root, "Opening.wav"), seconds=0.1)
        track = pm.track_id("opening.wav")
        self.assertEqual(proto.feed(b"LOAD %d\nLIST\nLOAD %d\n" % (track, track)),
                         ["ERR LOAD %d nofile" % track, "TRACKS 7,%d" % track, "OK LOAD %d 100" % track])
        player.close()

    def card_board(self):
        """A Board whose card is self.card: a folder, or None with none in.
        A card put (back) in is silent until it is mounted, as on the S3."""
        test = self
        test.card = None
        test.mounted = None         # the folder now at /sd
        test.bus = None             # the SDCard holding the SPI bus
        test.mounts = 0
        test.dead = -5              # what reading a dead card returns; also False

        class SDCard:
            def __init__(self, **pins):
                if test.bus is not None:
                    raise OSError(-259, "ESP_ERR_INVALID_STATE")
                test.bus = self

            def readblocks(self, block, buf):
                return 0 if test.mounted and test.mounted == test.card else test.dead

            def deinit(self):
                test.bus = None

        def mount(sd, path):
            test.mounts += 1
            if test.card is None:
                raise OSError(16)
            test.mounted = test.card

        def umount(path):
            test.mounted = None

        machine = types.SimpleNamespace(SDCard=SDCard, Pin=lambda n: n)
        for patch in (mock.patch.dict(sys.modules, machine=machine),
                      mock.patch.object(os, "mount", mount, create=True),
                      mock.patch.object(os, "umount", umount, create=True)):
            patch.start()
            self.addCleanup(patch.stop)
        board = pm.Board(cfg=object())
        board.flash_root = os.path.join(tempfile.mkdtemp(prefix="noflash-"), "tracks")

        def tracks():
            board.names.clear()
            if board.root == "/sd" and test.mounted:
                board.names.update(pm.index_tracks(os.listdir, test.mounted))
            return sorted(board.names)

        def open_track(name):
            if board.root != "/sd" or test.mounted != test.card:
                raise OSError(5)
            return open(os.path.join(test.mounted, name), "rb")

        board.tracks = tracks
        board.open_track = open_track
        return board

    def test_card_taken_out_and_put_back(self):
        board = self.card_board()
        card = tempfile.mkdtemp(prefix="card-")
        write_track(os.path.join(card, "007.wav"), seconds=0.1)
        self.card = card
        self.assertTrue(board.mount_sd())
        board.tracks()
        player = pm.AudioPlayer(board.open_track, lambda rate: None, clock=lambda: 0,
                                diff=lambda a, b: a - b, names=board.names)
        proto = pm.LineProtocol(player, board.tracks)
        diff = player.diff
        self.assertEqual(proto.feed(b"LOAD 7\n"), ["OK LOAD 7 100"])
        board.check_card(1000, diff)
        self.assertEqual(self.mounts, 1)        # a good card is left alone
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.card = None
            self.assertEqual(proto.feed(b"LOAD 7\n"), ["ERR LOAD 7 nofile"])
            board.check_card(2000, diff)
            self.assertIsNone(board.root)
            self.assertEqual(board.names, {})
            board.check_card(2500, diff)        # not every pass
            self.assertEqual(self.mounts, 2)
            board.check_card(3000, diff)
            self.assertEqual(proto.feed(b"LOAD 7\n"), ["ERR LOAD 7 nofile"])
            self.card = card
            board.check_card(4000, diff)
        self.assertEqual(proto.feed(b"LOAD 7\n"), ["OK LOAD 7 100"])
        self.assertEqual(said.getvalue().count("stopped answering"), 1)
        self.assertIn("mounted, tracks: [7]", said.getvalue())

    def test_card_swapped_between_checks(self):
        board = self.card_board()
        first, second = tempfile.mkdtemp(prefix="card-"), tempfile.mkdtemp(prefix="card-")
        write_track(os.path.join(first, "007.wav"), seconds=0.1)
        write_track(os.path.join(second, "008.wav"), seconds=0.1)
        self.card = first
        board.mount_sd()
        self.assertEqual(board.tracks(), [7])
        self.card = second
        self.dead = False
        with contextlib.redirect_stdout(io.StringIO()):
            board.check_card(1000, lambda a, b: a - b)
        self.assertEqual(sorted(board.names), [8])

    def test_card_put_in_after_the_start(self):
        board = self.card_board()
        self.assertFalse(board.mount_sd())
        self.card = tempfile.mkdtemp(prefix="card-")
        write_track(os.path.join(self.card, "007.wav"), seconds=0.1)
        with contextlib.redirect_stdout(io.StringIO()):
            board.check_card(0, lambda a, b: a - b)
        self.assertEqual(sorted(board.names), [7])

    def test_a_read_that_fails_is_answered(self):
        class Dying(io.BytesIO):
            def read(self, n=-1):
                raise OSError(5)
        player = pm.AudioPlayer(lambda name: Dying(), lambda rate: None, clock=lambda: 0,
                                diff=lambda a, b: a - b)
        self.assertEqual(pm.LineProtocol(player).feed(b"LOAD 7\nPLAY 7 0\n"),
                         ["ERR LOAD 7 nofile", "ERR PLAY 7 nofile"])

    def test_tone_is_whole_cycles(self):
        for rate in (48000, 44100):
            chunk = pm.tone_chunk(rate)
            samples = len(chunk) // 4
            self.assertEqual(samples % (rate // 1000), 0)
            left = [int.from_bytes(chunk[4 * i:4 * i + 2], "little", signed=True) for i in range(samples)]
            right = [int.from_bytes(chunk[4 * i + 2:4 * i + 4], "little", signed=True) for i in range(samples)]
            self.assertEqual(left, right)
            self.assertEqual(left[0], 0)
            self.assertAlmostEqual(max(left), 32767 // 4, delta=200)

    def load_config(self, name):
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, ROOT / "audio_box" / "player" / (name + ".py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def pins(self, cfg):
        names = [n for n in dir(cfg) if n.endswith("_PIN")]
        return {n: getattr(cfg, n) for n in names if getattr(cfg, n) is not None}

    def test_configs_use_each_pin_once(self):
        for name in ("player_config", "player_config_s3"):
            pins = self.pins(self.load_config(name))
            self.assertEqual(len(set(pins.values())), len(pins), name)
            self.assertEqual(len(pins), 10, name)

    def test_s3_pins_avoid_reserved_ones(self):
        cfg = self.load_config("player_config_s3")
        self.assertEqual(cfg.BOARD, "esp32s3")
        # strapping, USB, UART0 (REPL), flash, octal PSRAM, RGB LED
        reserved = {0, 3, 45, 46, 19, 20, 43, 44} | set(range(26, 38)) | {38, 48}
        for n, pin in self.pins(cfg).items():
            self.assertNotIn(pin, reserved, n)
            self.assertTrue(0 <= pin <= 48, n)
        self.assertIn(cfg.UART_ID, (1, 2))     # UART0 is the REPL
        self.assertEqual(set(cfg.LED_PINS), {38, 48})


if __name__ == "__main__":
    unittest.main()
