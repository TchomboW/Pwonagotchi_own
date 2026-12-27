#!/usr/bin/env python3
# Copyright (C) 2026 Tony Chen (TchomboW)
#
# Ported from jayofelony/pwnagotchi (ui/view.py, ui/faces.py, ui/fonts.py,
# ui/components.py, ui/hw/waveshare2in13_V3.py), which is licensed under GPLv3.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version. It is distributed WITHOUT ANY WARRANTY; see the GNU GPL for details.
# You should have received a copy of the GNU GPL along with this program; if
# not, see <https://www.gnu.org/licenses/>.
"""Pwonagotchi E-Ink Display — faithful port of pwnagotchi's Waveshare 2.13in V3 UI.

Layout, faces, fonts, status strings come from jayofelony/pwnagotchi
(ui/hw/waveshare2in13_V3.py, ui/view.py, ui/faces.py, ui/fonts.py,
ui/components.py, voice.py), rendered for the Waveshare 2.13inch e-Paper
HAT V3 panel: 250x122 landscape canvas, 1-bit, driver RAM 122x250 portrait
(getbuffer() rotates). The V3 chip needs its own command set (epd2in13_V3,
Waveshare V1.2 2022-08-9) — the old epd3in7 (3.7in) driver was the wrong
panel family and stalled every refresh on BUSY.

Refresh strategy = jay's: one full Clear + displayPartBaseImage at init,
then displayPartial (fast, flash-less) per frame.

Robustness retained: every EPD op runs in a bounded worker thread, driver
ReadBusy has a 30s deadline, 3 consecutive failures disable the display
(headless fallback). Self-contained: driver+epdconfig live in ./epd_v3/.
"""
import sys
import os
import time
import random
import logging
import textwrap
import threading
from datetime import datetime

# Self-contained driver package (repo root on sys.path, cwd-independent)
_REPO = os.path.dirname(os.path.abspath(__file__))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from epd_v3 import epd2in13_v3 as epd_mod
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger('pwonagotchi.display')

VERSION = 'v1.5.1'
VERSION_NUM = '1.5.1'
MAX_CONSECUTIVE_FAILURES = 3
OP_TIMEOUT = 35  # seconds per EPD op; driver ReadBusy times out at 30s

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

# waveshare2in13_V3.py layout() — exact coordinates (250x122 landscape).
# NOTE: no CHG block on this panel — jay's 2.13 V3 layout does not define
# it (faithful port). memtemp/lvl/crack are OUR additions (documented).
LAYOUT = {
    'width': 250, 'height': 122,
    'channel': (0, 0), 'aps': (28, 0), 'uptime': (185, 0),
    'line1_y': 14, 'line2_y': 108,
    'face': (0, 40), 'name': (5, 20),
    'status': (125, 20), 'status_max': 20,
    'shakes': (0, 109), 'mode': (225, 109),
    'crack': (2, 94),  # live CRK line, lower-left (production feature)
    'memtemp': (135, 77),  # right column: 9px clear of face ink (right edge
    #  x126, bottom y82 — Pi-measured), 7.7px above CRK, ends x<=236 of 250
    'gauges': (130, 70),  # CPU/MEM/TEMP bar gauges (right col, below status)
    'freq': (0, 0),  # top-bar FRQ text slot (freed by LVL removal)
}
# ui/fonts.py setup(10, 8, 10, 35, 25, 9) for waveshare2in13_V3
FONT_SIZES = {'bold': 10, 'bold_small': 8, 'medium': 10, 'huge': 35,
              'bold_big': 25, 'small': 9}
FONT_DIR = '/usr/share/fonts/truetype/dejavu'
STATUS_LINE_H = 12  # 10px font + 2px gap (Text.draw stacking)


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


def _cpu_stat_snapshot():
    with open('/proc/stat') as f:
        return [int(x) for x in f.readline().split()[1:]]


def get_sysstats():
    """Live CPU/MEM/TEMP/FREQ via the ORIGINAL pwnagotchi formulas
    (pwnagotchi/__init__.py mem_usage/cpu_load/temperature + memtemp freq).
    Numeric cpu/mem (percent) and temp (degC) as ints, -1 when the source
    is unavailable; freq as a short display string ('1.0G').
    """
    st = {'cpu': -1, 'mem': -1, 'temp': -1, 'freq': '--'}
    try:
        kb = {}
        with open('/proc/meminfo') as fp:
            for line in fp:
                for k in ('MemTotal', 'MemFree', 'Buffers', 'Cached', 'SReclaimable'):
                    if line.startswith(k + ':'):
                        kb[k] = int(line.split()[1])
        total = kb.get('MemTotal', 0)
        if total:
            avail = (kb.get('MemFree', 0) + kb.get('Buffers', 0) +
                     kb.get('Cached', 0) + kb.get('SReclaimable', 0))
            st['mem'] = int((total - avail) / total * 100)
    except Exception:
        pass
    try:
        s0 = _cpu_stat_snapshot()
        time.sleep(0.1)
        s1 = _cpu_stat_snapshot()
        diff = [b - a for a, b in zip(s0, s1)]
        idle = diff[3] + (diff[4] if len(diff) > 4 else 0)
        tot = sum(diff)
        if tot > 0:
            st['cpu'] = int((tot - idle) / tot * 100)
    except Exception:
        pass
    try:
        with open('/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq') as fp:
            st['freq'] = '%.1fG' % (float(fp.readline()) / 1000000)
    except Exception:
        pass
    try:
        with open('/sys/class/thermal/thermal_zone0/temp') as fp:
            st['temp'] = int(int(fp.read().strip()) / 1000)
    except Exception:
        pass
    return st


def get_memtemp():
    """Backward-compatible compact string ('m50% c12% f1.0G t39c')."""
    st = get_sysstats()
    def _p(v, suf):
        return ('%d%s' % (v, suf)) if v >= 0 else '--'
    return 'm%s c%s f%s t%s' % (_p(st['mem'], '%'), _p(st['cpu'], '%'),
                                st['freq'], _p(st['temp'], 'c'))


# ---------------------------------------------------------------- display class

class PwonagotchiDisplay:
    """Waveshare 2.13in V3 e-ink, pwnagotchi-style status screen."""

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
        """Initialize the panel: V3 init + full clear + partial base image."""
        if self._dead:
            return False
        try:
            def do():
                self.epd = epd_mod.EPD()
                self.epd.init()          # V3 command set (0x01=0xf9 etc.)
                self.epd.Clear(0xFF)     # one full flash to white
                blank = Image.new('1', (LAYOUT['width'], LAYOUT['height']), 255)
                self.epd.displayPartBaseImage(self.epd.getbuffer(blank))
                return True
            _run_bounded(do, OP_TIMEOUT, 'display init')
            self.initialized = True
            self._fail_streak = 0
            logger.info('E-Ink display initialized (2.13in V3, %dx%d landscape)',
                        self.width, self.height)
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
                     channel=None, pwnd_count=None, crack_info=None,
                     memtemp=None):
        """Draw the original pwnagotchi 2.13in V3 status frame; return PIL image."""
        # Canvas is the LANDSCAPE layout size (250x122) - the driver
        # getbuffer() rotates it into the panel's 122x250 portrait RAM.
        W, H = LAYOUT['width'], LAYOUT['height']
        img = Image.new('1', (W, H), 255)
        d = ImageDraw.Draw(img)
        f_bold = self._load_font(True, FONT_SIZES['bold'])
        f_med = self._load_font(False, FONT_SIZES['medium'])
        f_huge = self._load_font(True, FONT_SIZES['huge'])
        sysstats = get_sysstats()  # numeric CPU/MEM/TEMP + freq for the UI

        # separator lines (line1 / line2)
        d.line((0, LAYOUT['line1_y'], W, LAYOUT['line1_y']), fill=0)
        d.line((0, LAYOUT['line2_y'], W, LAYOUT['line2_y']), fill=0)

        # top bar: CH / APS / UP  (no CHG on the 2.13 V3 layout)
        self._labeled(d, LAYOUT['channel'], 'CH', channel if channel else '-', f_bold, f_med)
        aps_n = aps_count if aps_count is not None else 0
        self._labeled(d, LAYOUT['aps'], 'APS', '%d (00)' % aps_n, f_bold, f_med)
        self._labeled(d, LAYOUT['uptime'], 'UP', uptime or '00:00:00', f_bold, f_med)

        # FRQ (CPU frequency) in the freed top-bar slot: right-aligned
        # before UP, width-aware (replaces the removed LVL/XP counter).
        f_frq = self._load_font(True, FONT_SIZES['bold_small'])
        frq_txt = 'FRQ %s' % sysstats['freq']
        frq_x = LAYOUT['uptime'][0] - 4 - f_frq.getlength(frq_txt)
        d.text((frq_x, LAYOUT['freq'][1]), frq_txt, fill=0, font=f_frq)

        # face: mood-based, authentic Unicode face strings (Huge font)
        moods = ACTIVE_MOODS if network_status == 'connected' else IDLE_MOODS
        mood = moods[int(epoch_count) % len(moods)]
        face = random.choice(FACE_MOODS[mood])
        d.text(LAYOUT['face'], face, fill=0, font=f_huge)

        # name tag (view.py: Text('pwnagotchi>', font=fonts.Bold))
        d.text(LAYOUT['name'], 'pwnagotchi>', fill=0, font=f_bold)

        # status: voice string + version line, wrapped at 20 chars
        # (view.py on_starting appends "\n(vX.X.X.X)" to the status text)
        st_x, st_y = LAYOUT['status']
        msg = VOICE_LINES[int(epoch_count) % len(VOICE_LINES)]
        raw = msg + '\n(v%s)' % VERSION_NUM
        lines = []
        for seg in raw.split('\n'):
            lines.extend(textwrap.wrap(seg, LAYOUT['status_max']) or [''])
        for i, ln in enumerate(lines[:4]):
            d.text((st_x, st_y + i * STATUS_LINE_H), ln, fill=0, font=f_med)

        # system gauges: CPU / MEM / TEMP as horizontal bar gauges (replaces
        # the old one-line memtemp string; freq now lives in the top bar).
        f_g = self._load_font(True, FONT_SIZES['bold_small'])
        gx, gy = LAYOUT['gauges']
        lbl_w, bar_w, bar_h, row_h = 14, 48, 5, 8

        def _gauge(row, label, pct, vtxt):
            y = gy + row * row_h
            pct = 0 if pct < 0 else (100 if pct > 100 else pct)
            d.text((gx, y - 1), label, fill=0, font=f_g)
            bx = gx + lbl_w
            d.rectangle((bx, y, bx + bar_w, y + bar_h), outline=0)
            fw = int(bar_w * pct / 100)
            if fw > 0:
                d.rectangle((bx, y, bx + fw, y + bar_h), fill=0)
            d.text((bx + bar_w + 3, y - 1), vtxt, fill=0, font=f_g)

        _c, _m, _t = sysstats['cpu'], sysstats['mem'], sysstats['temp']
        _gauge(0, 'C', _c, ('%d%%' % _c) if _c >= 0 else '--')
        _gauge(1, 'M', _m, ('%d%%' % _m) if _m >= 0 else '--')
        # temp bar scaled to an 85c ceiling (Pi throttle threshold)
        _gauge(2, 'T', int(_t * 100 / 85) if _t >= 0 else 0,
               ('%dc' % _t) if _t >= 0 else '--')

        # CRK line: live scan status, lower-left (real orchestrator data —
        # the 'live crack' element; honest content, no fake animation)
        if crack_info:
            f_crk = self._load_font(True, FONT_SIZES['bold_small'])
            d.text(LAYOUT['crack'], str(crack_info)[:22], fill=0, font=f_crk)

        # bottom bar: PWND (shakes) + mode (view.py: both fonts.Bold)
        pwnd_n = pwnd_count if pwnd_count is not None else 0
        self._labeled(d, LAYOUT['shakes'], 'PWND ', '%d (00)' % pwnd_n, f_bold, f_med)
        d.text(LAYOUT['mode'], 'AUTO', fill=0, font=f_bold)
        return img

    def update_status(self, epoch_count, network_status, scan_results,
                      battery_level=None, uptime=None, aps_count=None,
                      channel=None, pwnd_count=None, crack_info=None,
                      memtemp=None):
        """Render + push one status frame via partial refresh (bounded)."""
        if self._dead:
            return False
        if not self.initialized and not self.init():
            return False
        try:
            img = self.render_frame(epoch_count, network_status, scan_results,
                                    battery_level, uptime, aps_count,
                                    channel, pwnd_count, crack_info,
                                    memtemp)

            def do():
                self.epd.displayPartial(self.epd.getbuffer(img))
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
            aps_count=126, channel='-', pwnd_count=9,
            crack_info='CRK 1.174 SSH-OK n=12')
        preview.save('/tmp/pwo_preview.png')
        print('preview saved: /tmp/pwo_preview.png')
        # buffer sanity: 250x122 rotates to 122x250; PIL pads 122-bit rows
        # to 16 bytes -> expected 16*250 = 4000
        try:
            buf = display.epd.getbuffer(preview)
            expected = ((display.epd.width + 7) // 8) * display.epd.height
            print('getbuffer len=%d expected=%d' % (len(buf), expected))
        except Exception as e:
            print('getbuffer check failed: %s' % e)
        ok = display.update_status(
            epoch_count=42, network_status='connected', scan_results='126 scans',
            battery_level=get_battery_level(), uptime=get_uptime(),
            aps_count=126, channel='-', pwnd_count=9,
            crack_info='CRK 1.174 SSH-OK n=12')
        print('update ok=%s' % ok)
        display.shutdown()
    else:
        print('Display unavailable (headless)')