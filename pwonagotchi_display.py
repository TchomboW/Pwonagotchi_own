#!/usr/bin/env python3
"""Pwonagotchi E-Ink Display Module — Waveshare 3.7inch (epd3in7, 280x480).

UI: pwnagotchi-style status screen (per Tony's reference photo, 2026-12-25):
inverted header + AUTO, status line, pixel mascot, flavor messages,
CHG/UP line, mem/cpu/freq/tem gauge block with real values, version+time.

Robustness (kept from the 2026-12-25 fix):
- Panel size taken from the driver (280x480), not hardcoded.
- No full-screen Clear() on init (GC waveform can stall BUSY).
- Every EPD op runs in a bounded worker thread; 3 consecutive failures
  -> headless fallback. Requires the ReadBusy() timeout patch in
  /home/pi/e-Paper/lib (.bak-20261225).
"""
import sys
import os
import time
import logging
import threading
from datetime import datetime

# Add e-Paper library to path
sys.path.insert(0, '/home/pi/e-Paper/lib')

from waveshare_epd import epd3in7
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger('pwonagotchi.display')

VERSION = 'v1.1.0'
MAX_CONSECUTIVE_FAILURES = 3
OP_TIMEOUT = 35  # seconds per EPD op; library ReadBusy times out at 30s
FLAVOR = [
    'Pretty fly 4 a Wi-Fi!',
    'No handshakes yet',
    'Keeping it crisp',
    'All caught up',
    'Sniffing mode',
]


class DisplayTimeout(Exception):
    pass


def _run_bounded(fn, timeout, what):
    """Run fn in a daemon worker thread; raise DisplayTimeout if it overruns.

    The orphaned thread (if any) self-terminates via the patched library
    ReadBusy timeout, so it cannot hold the SPI bus forever.
    """
    result = {}

    def runner():
        try:
            result['v'] = fn()
        except BaseException as e:  # noqa: BLE001
            result['e'] = e

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise DisplayTimeout('%s exceeded %ss (panel BUSY stuck?)' % (what, timeout))
    if 'e' in result:
        raise result['e']
    return result.get('v')


# ---------------------------------------------------------------- system stats

def get_sys_stats():
    """Real mem/cpu/freq/tem for the gauge block. All best-effort."""
    stats = {'mem': None, 'cpu': None, 'freq': None, 'tem': None}
    try:
        mi = {}
        with open('/proc/meminfo') as f:
            for line in f:
                k, _, v = line.partition(':')
                parts = v.split()
                if parts:
                    mi[k.strip()] = int(parts[0])
        total = mi.get('MemTotal', 0)
        avail = mi.get('MemAvailable', 0)
        if total:
            stats['mem'] = int(100 * (total - avail) / total)
    except Exception:
        pass
    try:
        def sample():
            with open('/proc/stat') as f:
                fields = f.readline().split()[1:]
            vals = list(map(int, fields))
            return sum(vals), vals[3]  # total jiffies, idle jiffies
        t1, i1 = sample()
        time.sleep(0.25)
        t2, i2 = sample()
        dt = t2 - t1
        if dt > 0:
            stats['cpu'] = max(0, min(100, int(100 * (1 - (i2 - i1) / dt))))
    except Exception:
        pass
    try:
        with open('/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq') as f:
            stats['freq'] = '%.1fG' % (int(f.read()) / 1e6)
    except Exception:
        stats['freq'] = '1.0G'
    try:
        with open('/sys/class/thermal/thermal_zone0/temp') as f:
            stats['tem'] = int(f.read()) // 1000
    except Exception:
        pass
    return stats


def get_battery_level():
    """Get battery level from PiSugar (if available)."""
    try:
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect('/tmp/pisugar-server.sock')
        s.send(b'get battery\n')
        response = s.recv(1024).decode().strip()
        s.close()
        if 'battery:' in response:
            return int(response.split(':')[1].replace('%', '').strip())
    except Exception:
        pass
    return None


def get_uptime():
    """System uptime as HH:MM:SS (reference-screen style)."""
    try:
        with open('/proc/uptime', 'r') as f:
            s = int(float(f.readline().split()[0]))
        days, s = divmod(s, 86400)
        h, s = divmod(s, 3600)
        m, sec = divmod(s, 60)
        base = '%02d:%02d:%02d' % (h, m, sec)
        return ('%dd ' % days) + base if days else base
    except Exception:
        return 'unknown'


# ---------------------------------------------------------------- drawing

def draw_mascot(d, cx, cy, s):
    """Blocky pwnagotchi-style face, 1-bit, drawn on a `s`-pixel grid."""
    # antenna: shaft + tip
    d.rectangle([cx - s // 2, cy - 8 * s, cx + s // 2, cy - 5 * s], fill=0)
    d.rectangle([cx - 2 * s, cy - 10 * s, cx + 2 * s, cy - 8 * s], fill=0)
    # head (thick outline = pixel-art look)
    d.ellipse([cx - 7 * s, cy - 5 * s, cx + 7 * s, cy + 7 * s], outline=0, width=s)
    # eyes
    d.rectangle([cx - 4 * s, cy - s, cx - 2 * s, cy + 2 * s], fill=0)
    d.rectangle([cx + 2 * s, cy - s, cx + 4 * s, cy + 2 * s], fill=0)
    # mouth
    d.rectangle([cx - 2 * s, cy + 4 * s, cx + 2 * s, cy + 5 * s], fill=0)


def draw_gauge(d, x, y, w, font_sm, font_val, label, value_text, frac):
    """Label + value + optional fill bar (frac 0..1 or None)."""
    d.text((x, y), label, fill=0, font=font_sm)
    d.text((x, y + 16), value_text, fill=0, font=font_val)
    if frac is not None:
        frac = max(0.0, min(1.0, frac))
        d.rectangle([x, y + 38, x + w - 8, y + 46], outline=0)
        if frac > 0.02:
            d.rectangle([x + 2, y + 40, x + 2 + int((w - 12) * frac), y + 44], fill=0)


# ---------------------------------------------------------------- display class

class PwonagotchiDisplay:
    """Manage e-ink display for Pwonagotchi status."""

    def __init__(self):
        self.epd = None
        self.width = 280   # provisional; overwritten from panel dims in init()
        self.height = 480
        self.initialized = False
        self._fail_streak = 0
        self._dead = False

    @staticmethod
    def _load_font(size):
        for path in ('/home/pi/e-Paper/pic/Font.ttc',
                     '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                     '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
        return ImageFont.load_default()

    def init(self):
        """Initialize the e-ink display (bounded, never hangs the caller)."""
        if self._dead:
            return False
        try:
            def do():
                self.epd = epd3in7.EPD()
                self.width, self.height = self.epd.width, self.epd.height
                self.epd.init(0)  # no Clear(): full frame write covers RAM
                return True
            _run_bounded(do, OP_TIMEOUT, 'display init')
            self.initialized = True
            self._fail_streak = 0
            logger.info('E-Ink display initialized (%dx%d)', self.width, self.height)
            return True
        except Exception as e:
            self._fail_streak += 1
            logger.error('Display init failed (%d/%d): %s',
                         self._fail_streak, MAX_CONSECUTIVE_FAILURES, e)
            if self._fail_streak >= MAX_CONSECUTIVE_FAILURES:
                self._dead = True
                logger.error('Display disabled after %d consecutive failures - running headless',
                             MAX_CONSECUTIVE_FAILURES)
            return False

    def render_frame(self, epoch_count, network_status, scan_results,
                     battery_level=None, uptime=None):
        """Draw the pwnagotchi-style status frame; return a PIL image."""
        W, H = self.width, self.height
        img = Image.new('1', (W, H), 255)
        d = ImageDraw.Draw(img)
        f_hdr = self._load_font(26)
        f_auto = self._load_font(17)
        f_st = self._load_font(17)
        f_msg = self._load_font(21)
        f_sm = self._load_font(14)
        f_val = self._load_font(17)

        # --- inverted header bar with AUTO indicator ---
        d.rectangle((0, 0, W, 52), fill=0)
        d.text((10, 12), 'PWONAGOTCHI', fill=255, font=f_hdr)
        d.text((W - 64, 17), 'AUTO', fill=255, font=f_auto)

        # --- status line ---
        net_disp = 'up' if network_status == 'connected' else 'down'
        d.text((10, 62), 'Ep:%s  Net:%s  %s' % (epoch_count, net_disp, scan_results),
               fill=0, font=f_st)

        # --- mascot ---
        draw_mascot(d, W // 2, 168, 6)

        # --- messages ---
        flavor = FLAVOR[int(epoch_count) % len(FLAVOR)]
        d.text((10, 252), str(scan_results), fill=0, font=f_msg)
        d.text((10, 282), flavor, fill=0, font=f_msg)

        # --- CHG / UP line ---
        chg = ('%s%%' % battery_level) if battery_level is not None else '--'
        d.text((10, 322), 'CHG:%s  UP:%s' % (chg, uptime or 'unknown'), fill=0, font=f_st)

        # --- gauge block: mem / cpu / freq / tem (real values) ---
        stats = get_sys_stats()
        gy = 356
        colw = (W - 20) // 4
        labels = ('mem', 'cpu', 'freq', 'tem')
        values = (
            ('%s%%' % stats['mem']) if stats['mem'] is not None else '--',
            ('%s%%' % stats['cpu']) if stats['cpu'] is not None else '--',
            stats['freq'] or '--',
            ('%sC' % stats['tem']) if stats['tem'] is not None else '--',
        )
        fracs = (
            (stats['mem'] / 100.0) if stats['mem'] is not None else None,
            (stats['cpu'] / 100.0) if stats['cpu'] is not None else None,
            None,  # freq: text only (reference style)
            (min(stats['tem'], 80) / 80.0) if stats['tem'] is not None else None,
        )
        for i in range(4):
            draw_gauge(d, 10 + i * colw, gy, colw, f_sm, f_val,
                       labels[i], values[i], fracs[i])

        # --- footer: version + timestamp ---
        d.text((10, H - 28), VERSION, fill=0, font=f_sm)
        ts = datetime.now().strftime('%Y-%m-%d %H:%M')
        d.text((W - 10 - len(ts) * 8, H - 28), ts, fill=0, font=f_sm)
        return img

    def update_status(self, epoch_count, network_status, scan_results, battery_level=None, uptime=None):
        """Render + push one status frame (bounded)."""
        if self._dead:
            return False
        if not self.initialized and not self.init():
            return False
        try:
            img = self.render_frame(epoch_count, network_status, scan_results,
                                    battery_level, uptime)

            def do():
                self.epd.display_1Gray(self.epd.getbuffer(img))
            _run_bounded(do, OP_TIMEOUT, 'display update')
            self._fail_streak = 0
            logger.debug('Display updated: epoch=%s net=%s', epoch_count, network_status)
            return True
        except Exception as e:
            self._fail_streak += 1
            logger.error('Display update failed (%d/%d): %s',
                         self._fail_streak, MAX_CONSECUTIVE_FAILURES, e)
            if self._fail_streak >= MAX_CONSECUTIVE_FAILURES:
                self._dead = True
                logger.error('Display disabled after %d consecutive failures - running headless',
                             MAX_CONSECUTIVE_FAILURES)
            return False

    def shutdown(self):
        """Deep-sleep the panel and release power (bounded, best-effort)."""
        if self.initialized and not self._dead:
            try:
                self.epd.sleep()
                logger.info('E-Ink display sleep')
            except Exception:
                pass


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    display = PwonagotchiDisplay()
    if display.init():
        print('Display initialized, showing test status...')
        # Render preview locally first (no panel needed) for layout checks
        preview = display.render_frame(42, 'connected', '126 scans',
                                       battery_level=get_battery_level(),
                                       uptime=get_uptime())
        preview.save('/tmp/pwo_preview.png')
        print('preview saved: /tmp/pwo_preview.png')
        ok = display.update_status(
            epoch_count=42, network_status='connected', scan_results='126 scans',
            battery_level=get_battery_level(), uptime=get_uptime())
        print('update ok=%s' % ok)
        display.shutdown()
    else:
        print('Display unavailable (headless)')
