#!/usr/bin/env python3
"""Pwonagotchi E-Ink Display — faithful port of pwnagotchi's Waveshare 3.7in UI.

Layout, faces, fonts, status strings and plugin elements come from
jayofelony/pwnagotchi (ui/hw/waveshare3in7.py, ui/view.py, ui/faces.py,
ui/fonts.py, ui/components.py, voice.py, plugins/default/memtemp.py),
rendered for the Waveshare 3.7in panel (480x280 landscape, 1-bit).

Robustness (2026-12-25 fixes retained): no full-screen Clear() on init,
every EPD op runs in a bounded worker thread, 3 consecutive failures
disable the display (headless fallback). Requires the ReadBusy() timeout
patch in /home/pi/e-Paper/lib (.bak-20261225).
"""
import sys
import os
import time
import random
import logging
import textwrap
import threading
from datetime import datetime

# Add e-Paper library to path
sys.path.insert(0, '/home/pi/e-Paper/lib')

from waveshare_epd import epd3in7
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger('pwonagotchi.display')

VERSION = 'v1.2.0'
MAX_CONSECUTIVE_FAILURES = 3
OP_TIMEOUT = 35  # seconds per EPD op; library ReadBusy times out at 30s

# ---------------------------------------------------------------- original UI assets
# pwnagotchi/ui/faces.py + defaults.toml [ui.faces] — glyph-safe subset
# (entries with Hangul/Kana dropped: DejaVuSansMono lacks those codepoints)
FACE_MOODS = {
    'awake':   ['(◕‿‿◕)'],
    'sleep':   ['(⇀‿‿↼)', '(≖‿‿≖)'],
    'happy':   ['(•‿‿•)', '(^‿‿^)'],
    'cool':    ['(⌐■_■)'],
    'intense': ['(°▃▃°)'],
    'bored':   ['(-__-)', '(—__—)'],
    'sad':     ['(≖__≖)'],
}
ACTIVE_MOODS = ('awake', 'happy', 'cool', 'intense')
IDLE_MOODS = ('sleep', 'bored', 'sad')

# pwnagotchi/voice.py — authentic status strings
VOICE_LINES = [
    "Hi, I'm Pwnagotchi! Starting ...",
    'New day, new hunt, new pwns!',
    'Hack the Planet!',
    'No more mister Wi-Fi!!',
    'Pretty fly 4 a Wi-Fi!',
    'Sniff. Deauth. Repeat.',
    'Good Pwning!',
    'Ensign, Engage!',
    'Free your Wi-Fi!',
    'Chevron Seven, locked.',
    'May the Wi-fi be with you',
    "I'm bored ...",
    'ZzzzZZzzzzZzzz',
]

# waveshare3in7.py layout() — exact coordinates (480x280 landscape)
LAYOUT = {
    'width': 480, 'height': 280,
    'channel': (0, 0), 'aps': (75, 0), 'chg': (267, 0),
    'uptime': (356, 0),  # 377 (original) clips HH:MM:SS past the 480px edge
    'line1_y': 25, 'line2_y': 255,
    'face': (0, 34), 'name': (35, 105),
    'status': (225, 35), 'status_max': 21,
    'shakes': (0, 258), 'mode': (430, 258),
    # memtemp plugin block (photo position on 3.7in), fields mem/cpu/freq/temp
    'memtemp_header': (248, 192), 'memtemp_data': (248, 216),  # 285 clips the 20-char header
}
# ui/fonts.py setup(20, 19, 20, 45, 35, 19) for waveshare3in7
FONT_SIZES = {'bold': 20, 'bold_small': 19, 'medium': 20, 'huge': 45,
              'bold_big': 35, 'small': 19}
FONT_DIR = '/usr/share/fonts/truetype/dejavu'
FIELD_WIDTH = 4  # memtemp pad_text width


class DisplayTimeout(Exception):
    pass


def _run_bounded(fn, timeout, what):
    """Run fn in a daemon worker thread; raise DisplayTimeout if it overruns."""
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


# ---------------------------------------------------------------- system data

def get_sys_stats():
    """Real mem/cpu/freq/tem for the memtemp block. All best-effort."""
    stats = {'mem': None, 'cpu': None, 'freq': None, 'temp': None}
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
            stats['mem'] = '%d%%' % int(100 * (total - avail) / total)
    except Exception:
        pass
    try:
        def sample():
            with open('/proc/stat') as f:
                vals = list(map(int, f.readline().split()[1:]))
            return sum(vals), vals[3]
        t1, i1 = sample()
        time.sleep(0.25)
        t2, i2 = sample()
        dt = t2 - t1
        if dt > 0:
            stats['cpu'] = '%d%%' % max(0, min(100, int(100 * (1 - (i2 - i1) / dt))))
    except Exception:
        pass
    try:
        with open('/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq') as f:
            stats['freq'] = '%.1fG' % (int(f.read()) / 1e6)
    except Exception:
        stats['freq'] = '--'
    try:
        with open('/sys/class/thermal/thermal_zone0/temp') as f:
            stats['temp'] = '%dC' % (int(f.read()) // 1000)
    except Exception:
        stats['temp'] = '--'
    return stats


def get_battery_level():
    """Battery level from PiSugar socket (if available)."""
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
    """System uptime as HH:MM:SS (original 'UP' element format)."""
    try:
        with open('/proc/uptime', 'r') as f:
            s = int(float(f.readline().split()[0]))
        days, s = divmod(s, 86400)
        h, s = divmod(s, 3600)
        m, sec = divmod(s, 60)
        base = '%02d:%02d:%02d' % (h, m, sec)
        return ('%dd ' % days) + base if days else base
    except Exception:
        return '00:00:00'


def pad_text(data):
    """memtemp.py pad_text: right-align into FIELD_WIDTH."""
    return ' ' * max(0, FIELD_WIDTH - len(str(data))) + str(data)


# ---------------------------------------------------------------- display class

class PwonagotchiDisplay:
    """Waveshare 3.7in e-ink, pwnagotchi-style status screen."""

    def __init__(self):
        self.epd = None
        self.width = LAYOUT['width']
        self.height = LAYOUT['height']
        self.initialized = False
        self._fail_streak = 0
        self._dead = False
        self._fonts = {}

    def _load_font(self, bold, size):
        key = (bold, size)
        if key in self._fonts:
            return self._fonts[key]
        name = 'DejaVuSansMono-Bold.ttf' if bold else 'DejaVuSansMono.ttf'
        font = None
        for path in (os.path.join(FONT_DIR, name),
                     '/home/pi/e-Paper/pic/Font.ttc'):
            try:
                font = ImageFont.truetype(path, size)
                break
            except Exception:
                pass
        if font is None:
            font = ImageFont.load_default()
        self._fonts[key] = font
        return font

    def init(self):
        """Initialize the panel (bounded, never hangs the caller)."""
        if self._dead:
            return False
        try:
            def do():
                self.epd = epd3in7.EPD()
                self.width, self.height = self.epd.width, self.epd.height
                self.epd.init(0)  # no Clear(): first full frame covers RAM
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

    def _labeled(self, d, pos, label, value, label_font, value_font):
        """components.py LabeledValue.draw — label + value side by side."""
        d.text(pos, label, fill=0, font=label_font)
        if value is not None:
            lx = pos[0] + d.textlength(label, font=label_font) + 2
            d.text((lx, pos[1]), str(value), fill=0, font=value_font)

    def render_frame(self, epoch_count, network_status, scan_results,
                     battery_level=None, uptime=None, aps_count=None,
                     channel=None, pwnd_count=None):
        """Draw the original pwnagotchi 3.7in status frame; return PIL image."""
        # NOTE: canvas is the LANDSCAPE layout size (480x280) - the vendor
        # getbuffer() transposes it into the panel's 280x480 RAM. Do not use
        # self.width/height here (those are the panel's native portrait dims).
        W, H = LAYOUT['width'], LAYOUT['height']
        img = Image.new('1', (W, H), 255)
        d = ImageDraw.Draw(img)
        f_bold = self._load_font(True, FONT_SIZES['bold'])
        f_med = self._load_font(False, FONT_SIZES['medium'])
        f_huge = self._load_font(True, FONT_SIZES['huge'])
        f_small = self._load_font(False, FONT_SIZES['small'])
        f_boldsm = self._load_font(True, FONT_SIZES['bold_small'])

        # separator lines (line1 / line2)
        d.line((0, LAYOUT['line1_y'], W, LAYOUT['line1_y']), fill=0)
        d.line((0, LAYOUT['line2_y'], W, LAYOUT['line2_y']), fill=0)

        # top bar: CH / APS / CHG / UP
        self._labeled(d, LAYOUT['channel'], 'CH', channel if channel else '--', f_bold, f_med)
        aps_n = aps_count if aps_count is not None else 0
        self._labeled(d, LAYOUT['aps'], 'APS', '%d (00)' % aps_n, f_bold, f_med)
        chg = ('%d%%' % battery_level) if battery_level is not None else '--'
        self._labeled(d, LAYOUT['chg'], 'CHG', chg, f_bold, f_med)
        self._labeled(d, LAYOUT['uptime'], 'UP', uptime or '00:00:00', f_bold, f_med)

        # face: mood-based, authentic Unicode face strings (Huge font)
        moods = ACTIVE_MOODS if network_status == 'connected' else IDLE_MOODS
        mood = moods[int(epoch_count) % len(moods)]
        face = random.choice(FACE_MOODS[mood])
        d.text(LAYOUT['face'], face, fill=0, font=f_huge)

        # name tag
        d.text(LAYOUT['name'], 'pwnagotchi>', fill=0, font=f_bold)

        # status: voice string wrapped at 21 chars + version line
        st_x, st_y = LAYOUT['status']
        msg = VOICE_LINES[int(epoch_count) % len(VOICE_LINES)]
        lines = textwrap.wrap(msg, LAYOUT['status_max']) or ['']
        for i, ln in enumerate(lines[:2]):
            d.text((st_x, st_y + i * 24), ln, fill=0, font=f_med)
        d.text((st_x, st_y + len(lines[:2]) * 24), VERSION, fill=0, font=f_small)

        # memtemp block: header + data (mem cpu freq temp), real values
        stats = get_sys_stats()
        fields = ('mem', 'cpu', 'freq', 'temp')
        header = ' '.join(pad_text(f) for f in fields)
        data = ' '.join(pad_text(stats[f]) for f in fields)
        d.text(LAYOUT['memtemp_header'], header, fill=0, font=f_small)
        d.text(LAYOUT['memtemp_data'], data, fill=0, font=f_small)

        # bottom bar: PWND (shakes) + mode
        pwnd_n = pwnd_count if pwnd_count is not None else 0
        self._labeled(d, LAYOUT['shakes'], 'PWND ', '%d (00)' % pwnd_n, f_bold, f_med)
        d.text(LAYOUT['mode'], 'AUTO', fill=0, font=f_boldsm)
        return img

    def update_status(self, epoch_count, network_status, scan_results,
                      battery_level=None, uptime=None, aps_count=None,
                      channel=None, pwnd_count=None):
        """Render + push one status frame (bounded)."""
        if self._dead:
            return False
        if not self.initialized and not self.init():
            return False
        try:
            img = self.render_frame(epoch_count, network_status, scan_results,
                                    battery_level, uptime, aps_count,
                                    channel, pwnd_count)

            def do():
                self.epd.display_1Gray(self.epd.getbuffer(img))
            _run_bounded(do, OP_TIMEOUT, 'display update')
            self._fail_streak = 0
            logger.debug('Display updated: epoch=%s', epoch_count)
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
        """Deep-sleep the panel (bounded, best-effort)."""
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
        print('Display initialized, rendering test frame...')
        preview = display.render_frame(
            42, 'connected', '126 scans',
            battery_level=get_battery_level(), uptime=get_uptime(),
            aps_count=126, channel='--', pwnd_count=9)
        preview.save('/tmp/pwo_preview.png')
        print('preview saved: /tmp/pwo_preview.png')
        # buffer sanity check (catches orientation/size mistakes without panel)
        try:
            buf = display.epd.getbuffer(preview)
            print('getbuffer len=%d expected=%d' % (len(buf), display.epd.width * display.epd.height // 8))
        except Exception as e:
            print('getbuffer check failed: %s' % e)
        ok = display.update_status(
            epoch_count=42, network_status='connected', scan_results='126 scans',
            battery_level=get_battery_level(), uptime=get_uptime(),
            aps_count=126, channel='--', pwnd_count=9)
        print('update ok=%s' % ok)
        display.shutdown()
    else:
        print('Display unavailable (headless)')
