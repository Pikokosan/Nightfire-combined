# Player soak test on the ESP32 itself, no DAC or SD card needed: plays a
# long track from the board's own flash through the real I2S, in a loop like
# player_main.main() (UART checked, a STATUS answered every 500 ms), and
# measures what a few seconds can't show:
# - the longest gap between I2S writes (more than the DMA buffer, ~85 ms at
#   48 kHz, is a dropout);
# - the player's position against the board's clock over minutes: its rate
#   (the sample clock's error, ppm) and how far it wanders from that rate;
# - free memory, lowest seen.
#
# Run from the PC (makes /soak/NNN.wav on first use, ~3 MB per 16 s at 48 kHz):
#   mpremote connect COM3 run audio_box/player/soak_test.py
# or at the REPL: import soak_test; soak_test.run(rate=44100, seconds=60, plays=3)
# From the SD card instead of the flash (mounts it at /sd; stop the player
# first, it holds the card): soak_test.run(root="/sd/soak", seconds=300, plays=1)
# Delete the track afterwards: soak_test.clean() (or clean("/sd/soak"))

import gc
import os
import struct
import time

import player_main as pm

ROOT = "/soak"


def mount(root):
    """Mount the SD card if root is on it."""
    if root.startswith("/sd") and "sd" not in os.listdir("/"):
        board = pm.Board()
        if not board.mount_sd():
            raise OSError("no SD card: %s" % board.sd_error)


def make_track(track, rate, seconds, root=ROOT):
    name = "%s/%03d.wav" % (root, track)
    size = rate * 4 * seconds
    try:
        if os.stat(name)[6] == 44 + size:
            return name
    except OSError:
        pass
    try:
        os.mkdir(root)
    except OSError:
        pass
    print("writing %s: %d s at %d Hz (%d KB)..." % (name, seconds, rate, size // 1024))
    t0 = time.ticks_ms()
    chunk = pm.tone_chunk(rate, samples=rate // 10)       # 100 ms of tone
    with open(name, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + size) + b"WAVEfmt " +
                struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16))
        f.write(b"data" + struct.pack("<I", size))
        left = size
        while left > 0:
            n = min(left, len(chunk))
            f.write(chunk if n == len(chunk) else chunk[:n])
            left -= n
    print("  written in %d s" % (time.ticks_diff(time.ticks_ms(), t0) // 1000))
    return name


class TimedI2S:
    """Wraps the real I2S and times the gaps between writes."""

    def __init__(self, i2s, stats):
        self.i2s = i2s
        self.stats = stats

    def write(self, buf):
        s = self.stats
        start = time.ticks_us()
        if s["last_end"] is not None:
            gap = time.ticks_diff(start, s["last_end"])
            if gap > s["max_gap"]:
                s["max_gap"] = gap
            if gap > 20000:
                s["gaps_20ms"] += 1
        n = self.i2s.write(buf)
        s["last_end"] = time.ticks_us()
        s["writes"] += 1
        return n

    def deinit(self):
        self.stats["last_end"] = None
        self.i2s.deinit()


def run(rate=48000, seconds=60, plays=3, track=901, root=ROOT):
    mount(root)
    board = pm.Board()
    make_track(track, rate, seconds, root)
    print("playing from", root)
    stats = {"last_end": None, "max_gap": 0, "gaps_20ms": 0, "writes": 0}
    player = pm.AudioPlayer(lambda name: open(root + "/" + name, "rb"),
                            lambda r: TimedI2S(board.make_i2s(r), stats), mute=board.make_mute())
    proto = pm.LineProtocol(player, lambda: sorted(pm.index_tracks(os.listdir, root)))
    uart = board.make_uart()
    print(proto.feed(b"PING\nLOAD %d\n" % track))
    gc.collect()
    mem_min = gc.mem_free()
    worst_service = 0
    junk = 0
    ok = True
    for play in range(plays):
        stats["max_gap"] = 0
        stats["gaps_20ms"] = 0
        points = []                    # (ms since PLAY, reported position)
        proto.feed(b"PLAY %d 0\n" % track)
        t0 = time.ticks_ms()
        next_poll = 500
        next_note = 10000
        while player.state == pm.STATE_PLAYING:
            if uart.any():             # nothing is wired: count noise
                junk += len(uart.read() or b"")
            now = time.ticks_diff(time.ticks_ms(), t0)
            if now >= next_poll:
                next_poll += 500
                reply = proto.feed(b"STATUS\n")[0].split()
                if reply[3] == "1":
                    points.append((time.ticks_diff(time.ticks_ms(), t0), int(reply[2])))
                free = gc.mem_free()
                if free < mem_min:
                    mem_min = free
            if now >= next_note:
                next_note += 10000
                print("  play %d: %d s, max gap so far %.1f ms" % (play + 1, now // 1000, stats["max_gap"] / 1000))
            a = time.ticks_us()
            player.service()
            d = time.ticks_diff(time.ticks_us(), a)
            if d > worst_service:
                worst_service = d
        ended = time.ticks_diff(time.ticks_ms(), t0)
        # The position's rate from the points 2 s in to the end (least
        # squares, in exact integers: the ESP32's floats are single precision).
        pts = [p for p in points if p[0] >= 2000]
        n = len(pts)
        sx = sum(p[0] for p in pts)
        sy = sum(p[1] for p in pts)
        sxx = n * sum(p[0] * p[0] for p in pts) - sx * sx
        sxy = n * sum(p[0] * p[1] for p in pts) - sx * sy
        ppm = (sxy - sxx) * 1000000 // sxx
        slope = 1 + ppm / 1e6
        mx = sx / n
        my = sy / n
        resid = max(abs(p[1] - (my + slope * (p[0] - mx))) for p in pts)
        offset = my - slope * mx       # position at PLAY + 0 on that line
        buffer_ms = pm.I2S_BUFFER_BYTES * 1000 / (rate * 4)
        dropout = stats["max_gap"] > buffer_ms * 1000 * 0.8
        ok = ok and not dropout and player.events == ["ENDED %d" % track]
        print("play %d at %d Hz: ended at %d ms (track %d ms + %.0f ms buffer), events %s" % (
            play + 1, rate, ended, seconds * 1000, buffer_ms, player.events))
        print("  writes %d, max gap %.1f ms (buffer %.0f ms)%s, gaps over 20 ms: %d" % (
            stats["writes"], stats["max_gap"] / 1000, buffer_ms, "  DROPOUT" if dropout else "",
            stats["gaps_20ms"]))
        print("  position: rate %+d ppm against the board's clock, line starts at %+.1f ms, "
              "wanders at most %.1f ms (%d STATUS points)" % (ppm, offset, resid, n))
        player.events.clear()
    print("worst service() %.1f ms, lowest free memory %d KB, UART noise %d bytes" % (
        worst_service / 1000, mem_min // 1024, junk))
    print("soak:", "ok" if ok else "FAIL")
    return ok


def clean(root=ROOT):
    mount(root)
    for name in os.listdir(root):
        os.remove(root + "/" + name)
    os.rmdir(root)
    print("removed", root)


if __name__ == "__main__":
    run()
