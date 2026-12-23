# Audio box player (audio_box/design.md, step 4): an ESP32 with a PCM5102A
# I2S DAC and an SD card, driven by the audio box's nRF over UART.
#
# Tracks are .wav files in the root of the SD card: 16-bit stereo PCM at 44.1
# or 48 kHz. The radio and the UART carry a track number, not a name:
# 001.wav to 999.wav are 1 to 999, and any other name has a number worked out
# from it (track_id), which the app works out the same way. The names are
# read when the card is mounted: the box waits only 80 ms for a reply, and
# reading a full card takes longer. LIST reads them again. The right channel carries the LTC the nRF decodes; the
# left goes to the amplifier.
#
# UART protocol, one line each way, ASCII, "\n" ends a line:
#   PING              -> PONG audio-player <version>
#   LIST              -> TRACKS <n>,<n>,...
#   LOAD n            -> OK LOAD n <length_ms>     | ERR LOAD n <why>
#   PLAY n from_ms    -> OK PLAY n <start_ms>      | ERR PLAY n <why>
#   STOP              -> OK STOP
#   STATUS            -> STATUS n <pos_ms> <state> <length_ms>
#   (state as SHOW_TIME: 0 stopped, 1 playing, 3 ended)
#   LINK 0|1          -> (no answer) the box hears the main controller or not
#   anything else     -> ERR ?
# <why> is nofile, format, range, busy or clash (two files on the card have
# this number: rename one). When a track ends the player also
# sends "ENDED n" unasked. <start_ms> is how long after OK PLAY the track's
# first sample comes out: the I2S DMA buffer is full of silence when it
# starts, so the first data waits behind it (85 ms at 48 kHz, 93 at 44.1;
# the soak test measured the position starting 86 / 93 ms after PLAY).
# The box holds its position at from_ms until then.
#
# Watchdog: while it plays, the box asks STATUS every 500 ms. If no command
# comes for LINK_TIMEOUT_MS (a pulled wire, a hung box) the player stops on
# its own: the box has stopped the show by then (it gives up after two
# missed polls), and its STOP may never have arrived.
#
# LINK doesn't count for the watchdog: the box sends it whether or not it
# still thinks a track is playing.
#
# Status LED (the ESP32-S3 board's WS2812, LED_PINS in player_config):
#   green, steady     the box hears the main controller (app and bridge)
#   red, blinking     the box runs but doesn't hear the controller
#   blue, steady      no LINK from the box for LED_BOX_TIMEOUT_MS
#
# The position is what has gone into I2S minus what is still buffered, so
# it is only as good as that estimate (a few ms). The box follows it (LTC
# from the DAC's output was planned as the real position; dropped for now,
# 2026-12-17).
#
# Stall check: that position is only right while the DMA buffer never runs
# dry. If the gap between two I2S writes reaches STALL_FRACTION of the
# buffer (a stalled SD card read, a long GC pause), the DAC may have played
# silence the position doesn't know about, so the player stops (fail-stop):
# the box's next STATUS sees it stopped and stops the show. It prints why.
#
# SD card taken out and put back: a card that lost power answers nothing until
# it is mounted again. While nothing plays, the player reads one sector every
# CARD_CHECK_MS (~1 ms); if that fails, or there was no card, it mounts the
# card (~65 ms, ~25 ms with none in) and reads the names again. A card pulled
# while it plays stops the music; it never starts again by itself.

import binascii
import time

APP_NAME = "audio-player"
APP_VERSION = "0.3.3"

STATE_STOPPED = 0
STATE_PLAYING = 1
STATE_ENDED = 3

CHUNK_BYTES = 4096            # ~21 ms of 48 kHz stereo per I2S write
I2S_BUFFER_BYTES = 16384      # DMA buffer: ~85 ms at 48 kHz
LINK_TIMEOUT_MS = 2000        # playing with no command for this long: stop
STALL_FRACTION = 0.8          # a gap between I2S writes this much of the buffer: stop
CARD_CHECK_MS = 1000          # nothing playing: check the SD card this often
LED_BOX_TIMEOUT_MS = 5000     # no LINK for this long: the box is silent (it sends one every 2 s)
LED_BLINK_MS = 500
LED_LINKED = (0, 24, 0)       # dim: at full brightness the LED is blinding
LED_LOST = (32, 0, 0)
LED_NO_BOX = (0, 0, 32)
LED_OFF = (0, 0, 0)
WHYS = ("nofile", "format", "range", "busy", "clash")


class WavError(Exception):
    pass


def track_id(name):
    """The track number of a .wav file name, or None if it isn't one: 1-999
    for a name that is just that number, else 1000-65535 from a CRC of the
    name with A-Z in lower case. The app has the same rule
    (nightfire-app/lib/scripts/show_audio.dart): change both or neither."""
    raw = name.encode().lower()         # bytes: only A-Z change
    if len(raw) < 5 or not raw.endswith(b".wav"):
        return None
    stem = raw[:-4]
    if len(stem) <= 3 and stem.isdigit() and int(stem) > 0:
        return int(stem)
    return 1000 + (binascii.crc32(raw) & 0xFFFFFFFF) % 64536


def wav_info(f):
    """(rate, data_start, data_bytes) of a 16-bit stereo PCM WAV file, read
    from its header; WavError if it isn't one."""
    head = f.read(12)
    if len(head) < 12 or head[0:4] != b"RIFF" or head[8:12] != b"WAVE":
        raise WavError("not a WAV file")
    rate = None
    pos = 12
    while True:
        chunk = f.read(8)
        if len(chunk) < 8:
            raise WavError("no data chunk")
        kind = chunk[0:4]
        size = int.from_bytes(chunk[4:8], "little")
        body = pos + 8
        if kind == b"fmt ":
            fmt = f.read(size)
            if len(fmt) < 16:
                raise WavError("short fmt")
            tag = int.from_bytes(fmt[0:2], "little")
            channels = int.from_bytes(fmt[2:4], "little")
            rate = int.from_bytes(fmt[4:8], "little")
            bits = int.from_bytes(fmt[14:16], "little")
            if tag != 1 or channels != 2 or bits != 16 or rate not in (44100, 48000):
                raise WavError("need 16-bit stereo PCM at 44.1 or 48 kHz")
        elif kind == b"data":
            if rate is None:
                raise WavError("data before fmt")
            return rate, body, size - size % 4
        pos = body + size + (size & 1)      # chunks are padded to even sizes
        f.seek(pos)


class AudioPlayer:
    """Plays one track at a time into I2S.

    open_file(name) opens a track file for reading (bytes); make_i2s(rate)
    returns an object with write(buf) (blocks while the DMA buffer is full)
    and deinit(); clock() is ticks_ms. service() feeds one chunk and must be
    called often while playing."""

    def __init__(self, open_file, make_i2s, clock=None, diff=None, buffer_bytes=I2S_BUFFER_BYTES,
                 mute=None, names=None):
        self.open_file = open_file
        self.names = {} if names is None else names     # track -> file name, "" if two files clash
        self.make_i2s = make_i2s
        self.clock = clock or time.ticks_ms
        self.diff = diff or time.ticks_diff
        self.buffer_bytes = buffer_bytes
        self.mute = mute            # mute(True/False): the DAC's XSMT pin, or None
        self.buf = bytearray(CHUNK_BYTES)
        self.track = 0
        self.state = STATE_STOPPED
        self.length_ms = 0
        self.rate = 48000
        self.file = None
        self.i2s = None
        self.start_ms = 0           # track position the play started from
        self.written = 0            # bytes into I2S since then
        self.left = 0               # data bytes still to send
        self.eof_ms = None          # when the last data went in
        self.stopped_pos = 0
        self.events = []            # lines to send unasked ("ENDED n")
        self.last_write_ms = None   # when the last I2S write returned
        self.fault = None           # why the player last stopped itself (a stall)

    @staticmethod
    def file_name(track):
        return "%03d.wav" % track

    def probe(self, track):
        """(rate, data_start, data_bytes) of a track, or raises."""
        if not 1 <= track <= 65535:
            raise WavError("range")
        name = self.names.get(track)
        if name == "":
            raise WavError("clash")
        if name is None:
            if track > 999:
                raise WavError("nofile")
            name = self.file_name(track)
        try:
            f = self.open_file(name)
        except OSError:
            raise WavError("nofile")
        try:
            return f, wav_info(f)
        except WavError:
            f.close()
            raise WavError("format")
        except OSError:                 # the card went away under it
            f.close()
            raise WavError("nofile")

    def bytes_per_ms(self):
        return self.rate * 4 / 1000

    def start_delay_ms(self):
        """From play() to the first sample out: the DMA buffer's length."""
        return self.buffer_bytes * 1000 // (self.rate * 4)

    def load(self, track):
        """Check a track; length in ms. Refused while playing."""
        if self.state == STATE_PLAYING:
            raise WavError("busy")
        f, (rate, start, size) = self.probe(track)
        f.close()
        self.close()
        self.track = track
        self.rate = rate
        self.length_ms = size * 1000 // (rate * 4)
        self.state = STATE_STOPPED
        self.stopped_pos = 0
        return self.length_ms

    def play(self, track, from_ms):
        """Start (or restart) track at from_ms."""
        f, (rate, start, size) = self.probe(track)
        length_ms = size * 1000 // (rate * 4)
        if not 0 <= from_ms < length_ms:
            f.close()
            raise WavError("range")
        self.close()
        skip = (from_ms * rate // 1000) * 4
        f.seek(start + skip)
        self.file = f
        self.track = track
        self.rate = rate
        self.length_ms = length_ms
        self.start_ms = from_ms
        self.written = 0
        self.left = size - skip
        self.eof_ms = None
        self.last_write_ms = None
        self.fault = None
        self.i2s = self.make_i2s(rate)
        if self.mute:
            self.mute(False)
        self.state = STATE_PLAYING

    def stop(self):
        """Stop at once (safe to repeat). The position stays where it was."""
        if self.state != STATE_STOPPED:
            self.stopped_pos = self.position_ms()
        self.close()
        self.state = STATE_STOPPED

    def close(self):
        if self.mute:
            self.mute(True)
        if self.i2s is not None:
            self.i2s.deinit()
            self.i2s = None
        if self.file is not None:
            self.file.close()
            self.file = None

    def position_ms(self):
        if self.state == STATE_PLAYING:
            if self.eof_ms is not None:
                # Everything is in; the buffer drains on the clock.
                gone = self.written - self.buffer_bytes + self.diff(self.clock(), self.eof_ms) * self.bytes_per_ms()
                played = min(self.written, max(0, gone))
            else:
                played = max(0, self.written - self.buffer_bytes)
            return min(self.length_ms, self.start_ms + int(played / self.bytes_per_ms()))
        if self.state == STATE_ENDED:
            return self.length_ms
        return self.stopped_pos

    def stall_limit_ms(self):
        return int(self.buffer_bytes * STALL_FRACTION * 1000 // (self.rate * 4))

    def stalled(self):
        """True (and the player stopped) if the DMA buffer may have run dry
        since the last write."""
        if self.last_write_ms is None:
            return False
        gap = self.diff(self.clock(), self.last_write_ms)
        if gap < self.stall_limit_ms():
            return False
        self.stop()
        self.fault = "stall %d ms" % gap
        print("player: %d ms between I2S writes (limit %d ms), stopped" % (gap, self.stall_limit_ms()))
        return True

    def write(self, buf):
        self.i2s.write(buf)
        self.last_write_ms = self.clock()

    def service(self):
        """Feed one chunk. True if it did anything."""
        if self.state != STATE_PLAYING:
            return False
        if self.stalled():
            return True
        if self.eof_ms is None:
            n = self.file.readinto(self.buf) if self.left > 0 else 0
            n = min(n, self.left)
            n -= n % 4
            if n > 0:
                self.write(memoryview(self.buf)[:n])
                self.written += n
                self.left -= n
                return True
            # The end of the data: push silence through so the last samples
            # play, and time the drain.
            self.eof_ms = self.clock()
            for i in range(len(self.buf)):
                self.buf[i] = 0
            return True
        if self.diff(self.clock(), self.eof_ms) * self.bytes_per_ms() >= self.buffer_bytes:
            self.close()
            self.state = STATE_ENDED
            self.events.append("ENDED %d" % self.track)
            return True
        # Keep the DAC fed with silence while the real data drains.
        self.write(memoryview(self.buf)[:CHUNK_BYTES // 4])
        return True

    def status(self):
        return self.track, self.position_ms(), self.state, self.length_ms


class LineProtocol:
    """The UART protocol: feed(bytes) -> reply lines (str, no newline)."""

    def __init__(self, player, tracks=None):
        self.player = player
        self.tracks = tracks        # tracks() -> list of track numbers
        self.pending = b""
        self.heard_ms = player.clock()  # when the last real command came
        self.linked = None              # LINK: the box hears the controller
        self.linked_ms = 0              # when the last LINK came

    def feed(self, data):
        self.pending += data
        out = []
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            line = line.strip()
            if line in (b"LINK 0", b"LINK 1"):
                self.linked = line == b"LINK 1"
                self.linked_ms = self.player.clock()
            elif line:
                reply = self.command(line.decode("ascii", "replace"))
                if reply != "ERR ?":        # junk doesn't count as the box
                    self.heard_ms = self.player.clock()
                out.append(reply)
        if len(self.pending) > 200:
            self.pending = b""          # no line that long is valid
        return out

    def watchdog(self):
        """Stop a playing track if the box has been silent for
        LINK_TIMEOUT_MS. True if it just did."""
        p = self.player
        if p.state == STATE_PLAYING and p.diff(p.clock(), self.heard_ms) > LINK_TIMEOUT_MS:
            p.stop()
            return True
        return False

    def command(self, line):
        words = line.split()
        name = words[0].upper()
        p = self.player
        try:
            if name == "PING" and len(words) == 1:
                return "PONG %s %s" % (APP_NAME, APP_VERSION)
            if name == "STATUS" and len(words) == 1:
                return "STATUS %d %d %d %d" % p.status()
            if name == "STOP" and len(words) == 1:
                p.stop()
                return "OK STOP"
            if name == "LIST" and len(words) == 1:
                return "TRACKS " + ",".join(str(t) for t in (self.tracks() if self.tracks else []))
            if name == "LOAD" and len(words) == 2:
                track = int(words[1])
                try:
                    return "OK LOAD %d %d" % (track, p.load(track))
                except WavError as e:
                    return "ERR LOAD %d %s" % (track, e.args[0] if e.args[0] in WHYS else "format")
            if name == "PLAY" and len(words) == 3:
                track, from_ms = int(words[1]), int(words[2])
                try:
                    p.play(track, from_ms)
                    return "OK PLAY %d %d" % (track, p.start_delay_ms())
                except WavError as e:
                    return "ERR PLAY %d %s" % (track, e.args[0] if e.args[0] in WHYS else "format")
        except ValueError:
            pass
        return "ERR ?"


class StatusLed:
    """Shows the box's link to the main controller (the header has the
    colours). write(color) sets the LED and is only called when the colour
    changes. If it fails the LED is given up on; the music plays on."""

    def __init__(self, proto, write):
        self.proto = proto
        self.write = write
        self.shown = None

    def color(self):
        proto = self.proto
        p = proto.player
        now = p.clock()
        if proto.linked is not None and p.diff(now, proto.linked_ms) > LED_BOX_TIMEOUT_MS:
            proto.linked = None         # stays silent when the ticks wrap
        if proto.linked is None:
            return LED_NO_BOX
        if proto.linked:
            return LED_LINKED
        return LED_OFF if (now // LED_BLINK_MS) % 2 else LED_LOST

    def service(self):
        if self.write is None:
            return
        color = self.color()
        if color == self.shown:
            return
        try:
            self.write(color)
            self.shown = color
        except Exception as e:
            print("player: status LED failed:", e)
            self.write = None


def index_tracks(listdir, root):
    """{track: file name} of the .wav files in root; "" for a number two files
    share, which then can't be played: the wrong music is worse than none."""
    out = {}
    for name in listdir(root):
        track = track_id(name)
        if track is None or name.startswith("."):      # "._x.wav": macOS leftovers
            continue
        if track in out:
            print("player: two files are track %d, rename one: %s" % (track, name))
            out[track] = ""
        else:
            out[track] = name
    return out


class Board:
    """The player's hardware from player_config (ESP32 or ESP32-S3 pins)."""

    def __init__(self, cfg=None):
        if cfg is None:
            try:
                import player_config as cfg
            except ImportError:
                cfg = None
        self.cfg = cfg
        self.root = None            # where the tracks are: "/sd", the flash, or none
        self.sd_error = None
        self.sd = None              # the mounted card
        self.sector = bytearray(512)
        self.checked_ms = None      # when check_card() last looked
        self.flash_root = "/tracks"
        self.names = {}             # track -> file name, kept by tracks()

    def get(self, name, default):
        return getattr(self.cfg, name, default)

    def mount_sd(self):
        """Mount the SD card at /sd. False (and sd_error says why) if there
        is no card or it can't be read; check_card() tries again."""
        import os
        from machine import Pin, SDCard
        sd = None
        try:
            sd = SDCard(slot=self.get("SD_SLOT", 2), sck=Pin(self.get("SD_SCK_PIN", 18)),
                        mosi=Pin(self.get("SD_MOSI_PIN", 23)), miso=Pin(self.get("SD_MISO_PIN", 19)),
                        cs=Pin(self.get("SD_CS_PIN", 5)))
            os.mount(sd, "/sd")
        except Exception as e:     # OSError with no card; ValueError for bad pins
            self.sd_error = repr(e)
            if sd is not None:
                sd.deinit()        # or the next try finds the SPI bus in use
            return False
        self.sd = sd
        self.root = "/sd"
        return True

    def card_answers(self):
        """True if the mounted card can still be read."""
        try:
            error = self.sd.readblocks(0, self.sector)
        except OSError:
            return False
        # 0 is good. A card that fails gives -5, or False if it could not
        # even be started (seen on the S3, MicroPython 1.29.0).
        return error == 0 and error is not False

    def drop_sd(self):
        """The card is gone: let go of it, so it can be mounted again. Not on
        to the flash's tracks: one could have the same name, and the wrong
        music is worse than none."""
        import os
        try:
            os.umount("/sd")
        except OSError:
            pass
        self.sd.deinit()
        self.sd = None
        self.root = None
        self.tracks()

    def check_card(self, now, diff):
        """Every CARD_CHECK_MS: notice a card taken out, mount one put in.
        Only while nothing plays (a mount takes most of the I2S buffer)."""
        if self.checked_ms is not None and diff(now, self.checked_ms) < CARD_CHECK_MS:
            return
        self.checked_ms = now
        if self.sd is not None:
            if self.card_answers():
                return
            self.drop_sd()
            print("player: the SD card stopped answering")
        if self.mount_sd():
            print("player: SD card mounted, tracks:", self.tracks())

    def use_flash(self):
        """With no SD card: tracks from flash_root (/tracks) if it exists,
        for bench tests with no card. True if it does."""
        import os
        try:
            os.listdir(self.flash_root)
        except OSError:
            return False
        self.root = self.flash_root
        return True

    def make_i2s(self, rate, ibuf=I2S_BUFFER_BYTES):
        from machine import I2S, Pin
        return I2S(self.get("I2S_ID", 0), sck=Pin(self.get("I2S_BCK_PIN", 26)),
                   ws=Pin(self.get("I2S_WS_PIN", 25)), sd=Pin(self.get("I2S_DIN_PIN", 22)),
                   mode=I2S.TX, bits=16, format=I2S.STEREO, rate=rate, ibuf=ibuf)

    def make_mute(self):
        from machine import Pin
        pin = self.get("DAC_XSMT_PIN", None)
        if pin is None:
            return None
        xsmt = Pin(pin, Pin.OUT, value=0)
        return lambda on: xsmt.value(0 if on else 1)

    def make_led(self):
        """write((r, g, b)) for the WS2812 on each of LED_PINS, or None."""
        pins = self.get("LED_PINS", ())
        if not pins:
            return None
        try:
            from machine import Pin
            from neopixel import NeoPixel
            leds = [NeoPixel(Pin(pin, Pin.OUT), 1) for pin in pins]
        except Exception as e:      # the music matters more than the LED
            print("player: no status LED:", e)
            return None

        def write(color):
            for led in leds:
                led[0] = color
                led.write()
        return write

    def make_uart(self):
        from machine import UART
        return UART(self.get("UART_ID", 2), baudrate=self.get("UART_BAUD", 115200),
                    tx=self.get("UART_TX_PIN", 17), rx=self.get("UART_RX_PIN", 16))

    def tracks(self):
        """Read the card's file names into names; the track numbers."""
        import os
        self.names.clear()          # the same dict: the player has it too
        if self.root is not None:
            try:
                self.names.update(index_tracks(os.listdir, self.root))
            except OSError:
                pass
        return sorted(self.names)

    def open_track(self, name):
        if self.root is None:
            raise OSError("no SD card")
        return open(self.root + "/" + name, "rb")


def tone_chunk(rate, hz=1000, level=0.25, samples=None):
    """Whole cycles of a sine on both channels (16-bit stereo), for selftest."""
    import math
    period = rate // hz
    n = samples or period * max(1, 1024 // period)
    n -= n % period
    out = bytearray(n * 4)
    amp = int(32767 * level)
    for i in range(n):
        v = int(amp * math.sin(2 * math.pi * i / period)) & 0xFFFF
        out[4 * i] = out[4 * i + 2] = v & 0xFF
        out[4 * i + 1] = out[4 * i + 3] = v >> 8
    return out


def selftest(seconds=2, cfg=None):
    """Bring-up check, run from the REPL: SD card, UART, and I2S at 48 and
    44.1 kHz with a 1 kHz tone (audible if the DAC is wired). Timing the
    writes checks the sample rate roughly even with no DAC (once the DMA
    buffer is full, writes go at the sample rate); soak_test.py measures
    it properly. Returns True if all is well."""
    board = Board(cfg)
    ok = True
    print("board:", board.get("BOARD", "esp32"))
    if board.mount_sd():
        print("sd: mounted, tracks", board.tracks())
    else:
        print("sd: none (%s)" % board.sd_error)
    try:
        board.make_uart()
        print("uart: UART%d tx %d rx %d at %d" % (board.get("UART_ID", 2), board.get("UART_TX_PIN", 17),
                                                 board.get("UART_RX_PIN", 16), board.get("UART_BAUD", 115200)))
    except Exception as e:
        print("uart: FAIL", repr(e))
        ok = False
    mute = board.make_mute()
    for rate in (48000, 44100):
        try:
            i2s = board.make_i2s(rate)
        except Exception as e:
            print("i2s %d: FAIL %r" % (rate, e))
            ok = False
            continue
        if mute:
            mute(False)
        chunk = tone_chunk(rate)
        for _ in range(I2S_BUFFER_BYTES // len(chunk) + 2):
            i2s.write(chunk)                        # fill the DMA buffer
        # A write returns when a whole DMA descriptor (256 frames, ~5.8 ms)
        # frees up, so timing just the first and last write can be off by
        # thousands of ppm over a few seconds. Fit a line through every
        # write's (time, bytes) instead, in exact integers.
        t0 = time.ticks_us()
        sent = 0
        n = st = ss = stt = sts = 0
        while sent < rate * 4 * seconds:
            sent += i2s.write(chunk)
            t = time.ticks_diff(time.ticks_us(), t0)
            n += 1
            st += t
            ss += sent
            stt += t * t
            sts += t * sent
        if mute:
            mute(True)
        i2s.deinit()
        # bytes per us = (n*sts - st*ss) / (n*stt - st*st); 4 bytes a frame
        num = (n * sts - st * ss) * 1000000
        den = (n * stt - st * st) * 4
        measured = num // den
        ppm = (num - rate * den) * 1000000 // (rate * den)
        # Only a coarse check: it catches a wrong rate setting (thousands of
        # ppm), not small errors; it reads a few hundred ppm off on an S3
        # whose clock the 60 s soak test (soak_test.py) puts within 2 ppm.
        good = abs(ppm) < 2000
        ok = ok and good
        print("i2s %d: %s, about %d Hz (coarse; soak_test.py measures it)" % (
            rate, "ok" if good else "FAIL", measured))
    print("selftest:", "ok" if ok else "FAIL")
    return ok


def main():
    """Run on the ESP32 (main.py calls this)."""
    board = Board()
    mounted = board.mount_sd()
    if not mounted:
        board.use_flash()
    board.tracks()
    files = ", ".join("%d %s" % (t, board.names[t] or "(clash)") for t in sorted(board.names))
    if mounted:
        sd_note = "tracks: %s" % files
    else:
        sd_note = "no SD card (%s), %s" % (board.sd_error, "tracks from %s: %s" % (
            board.root, files) if board.root else "running with no tracks")
    player = AudioPlayer(board.open_track, board.make_i2s, mute=board.make_mute(), names=board.names)
    proto = LineProtocol(player, board.tracks)
    uart = board.make_uart()
    led = StatusLed(proto, board.make_led())
    print("%s %s on %s: %s" % (APP_NAME, APP_VERSION, board.get("BOARD", "esp32"), sd_note))
    while True:
        try:
            # Every line goes out with a newline before it too, so junk on
            # the wire (the box resetting) is a line of its own, not part of
            # the next reply. LineProtocol skips the empty lines this makes.
            if uart.any():
                for reply in proto.feed(uart.read()):
                    uart.write("\n" + reply + "\n")
            while player.events:
                uart.write("\n" + player.events.pop(0) + "\n")
            if proto.watchdog():
                print("player: nothing from the box for %d ms, stopped" % LINK_TIMEOUT_MS)
            led.service()
            if not player.service():
                if player.state != STATE_PLAYING:
                    board.check_card(player.clock(), player.diff)
                time.sleep_ms(2)
        except Exception as e:
            # Fail-stop: the music stops, so the LTC stops and the modules stop.
            print("player error:", e)
            player.stop()
            time.sleep_ms(100)
