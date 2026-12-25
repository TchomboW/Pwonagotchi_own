#!/usr/bin/env python3
"""Pwonagotchi E-Ink Display Module — Waveshare 3.7inch (epd3in7, 280x480).

Fixes over previous version (2026-12-25):
- Panel size taken from the driver (280x480), not hardcoded 240x120.
  The old mismatch made getbuffer() silently return an all-white frame:
  the panel "updated" every epoch but showed nothing.
- No full-screen Clear() on init: the GC-waveform clear can stall BUSY;
  the first full frame covers RAM anyway.
- Every EPD op runs in a bounded worker thread (DisplayTimeout guard) so a
  stuck panel can never hang the daemon; 3 consecutive failures -> headless.
- Requires the ReadBusy() timeout patch in /home/pi/e-Paper/lib (see .bak).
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

MAX_CONSECUTIVE_FAILURES = 3
OP_TIMEOUT = 35  # seconds per EPD op; library ReadBusy times out at 30s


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
            logger.info('E-Ink display initialized (%dx%d)' % (self.width, self.height))
            return True
        except Exception as e:
            self._fail_streak += 1
            logger.error('Display init failed (%d/%d): %s' % (self._fail_streak, MAX_CONSECUTIVE_FAILURES, e))
            if self._fail_streak >= MAX_CONSECUTIVE_FAILURES:
                self._dead = True
                logger.error('Display disabled after %d consecutive failures - running headless' % MAX_CONSECUTIVE_FAILURES)
            return False

    def update_status(self, epoch_count, network_status, scan_results, battery_level=None, uptime=None):
        """Render + push one status frame (bounded)."""
        if self._dead:
            return False
        if not self.initialized and not self.init():
            return False

        try:
            W, H = self.width, self.height
            img = Image.new('1', (W, H), 255)
            d = ImageDraw.Draw(img)
            f_big = self._load_font(30)
            f_mid = self._load_font(24)
            f_sm = self._load_font(18)

            # Header bar
            d.rectangle((0, 0, W, 60), fill=0)
            d.text((12, 14), 'PWONAGOTCHI', fill=255, font=f_big)

            y = 80
            for line in ('Epoch: %s' % epoch_count,
                         'Net: %s' % network_status,
                         'Scans: %s' % scan_results):
                d.text((12, y), line, fill=0, font=f_mid)
                y += 44
            if battery_level is not None:
                d.text((12, y), 'Bat: %s%%' % battery_level,
                       fill=0 if battery_level > 20 else 128, font=f_mid)
                y += 44
            if uptime:
                d.text((12, y), 'Up: %s' % uptime, fill=0, font=f_mid)
                y += 44
            d.text((12, H - 36), datetime.now().strftime('%Y-%m-%d %H:%M:%S'), fill=0, font=f_sm)

            def do():
                self.epd.display_1Gray(self.epd.getbuffer(img))
            _run_bounded(do, OP_TIMEOUT, 'display update')
            self._fail_streak = 0
            logger.debug('Display updated: epoch=%s net=%s' % (epoch_count, network_status))
            return True
        except Exception as e:
            self._fail_streak += 1
            logger.error('Display update failed (%d/%d): %s' % (self._fail_streak, MAX_CONSECUTIVE_FAILURES, e))
            if self._fail_streak >= MAX_CONSECUTIVE_FAILURES:
                self._dead = True
                logger.error('Display disabled after %d consecutive failures - running headless' % MAX_CONSECUTIVE_FAILURES)
            return False

    def shutdown(self):
        """Deep-sleep the panel and release power (bounded, best-effort)."""
        if self.initialized and not self._dead:
            try:
                self.epd.sleep()
                logger.info('E-Ink display sleep')
            except Exception:
                pass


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
    """Get system uptime in human readable format."""
    try:
        with open('/proc/uptime', 'r') as f:
            uptime_seconds = float(f.readline().split()[0])
        days = int(uptime_seconds // 86400)
        hours = int((uptime_seconds % 86400) // 3600)
        minutes = int((uptime_seconds % 3600) // 60)
        if days > 0:
            return '%dd %dh' % (days, hours)
        if hours > 0:
            return '%dh %dm' % (hours, minutes)
        return '%dm' % minutes
    except Exception:
        return 'unknown'


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    display = PwonagotchiDisplay()
    if display.init():
        print('Display initialized, showing test status...')
        ok = display.update_status(
            epoch_count=1, network_status='connected', scan_results='3 targets',
            battery_level=get_battery_level(), uptime=get_uptime())
        print('update ok=%s' % ok)
        display.shutdown()
    else:
        print('Display unavailable (headless)')
