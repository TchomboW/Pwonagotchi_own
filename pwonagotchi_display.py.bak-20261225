#!/usr/bin/env python3
"""Pwonagotchi E-Ink Display Module for Waveshare 3.7inch."""
import sys
import os
import time
import logging
from datetime import datetime

# Add e-Paper library to path
sys.path.insert(0, '/home/pi/e-Paper/lib')

from waveshare_epd import epd3in7
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger('pwonagotchi.display')

class PwonagotchiDisplay:
    """Manage e-ink display for Pwonagotchi status."""
    
    def __init__(self):
        self.epd = None
        self.width = 240  # 3.7inch display resolution
        self.height = 120
        self.initialized = False
        
    def init(self):
        """Initialize the e-ink display."""
        try:
            self.epd = epd3in7.EPD()
            self.epd.init(0)
            self.epd.Clear(0xFF, 0)
            self.initialized = True
            logger.info('E-Ink display initialized')
            return True
        except Exception as e:
            logger.error(f'Display init failed: {e}')
            return False
        except Exception as e:
            signal.alarm(0)
            logger.error(f'Display init failed: {e}')
            return False
    
    def update_status(self, epoch_count, network_status, scan_results, battery_level=None, uptime=None):
        """Update the display with current status."""
        if not self.initialized:
            if not self.init():
                return False
        
        try:
            # Create image
            image = Image.new('1', (self.width, self.height), 255)  # 1-bit, white background
            draw = ImageDraw.Draw(image)
            
            # Try to load font, fallback to default
            try:
                font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 16)
                small_font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 12)
            except:
                font = ImageFont.load_default()
                small_font = font
            
            # Draw header
            draw.rectangle((0, 0, self.width, 20), fill=0)
            draw.text((5, 3), 'PWONAGOTCHI', fill=255, font=font)
            
            # Draw epoch info
            y_pos = 25
            draw.text((5, y_pos), f'Epoch: {epoch_count}', fill=0, font=small_font)
            y_pos += 18
            
            # Draw network status
            net_color = 0 if network_status == 'connected' else 128
            draw.text((5, y_pos), f'Net: {network_status}', fill=net_color, font=small_font)
            y_pos += 18
            
            # Draw scan results
            draw.text((5, y_pos), f'Scans: {scan_results}', fill=0, font=small_font)
            y_pos += 18
            
            # Draw battery if available
            if battery_level is not None:
                batt_color = 0 if battery_level > 20 else 128
                draw.text((5, y_pos), f'Battery: {battery_level}%', fill=batt_color, font=small_font)
                y_pos += 18
            
            # Draw uptime
            if uptime:
                draw.text((5, y_pos), f'Up: {uptime}', fill=0, font=small_font)
            
            # Draw timestamp
            timestamp = datetime.now().strftime('%H:%M:%S')
            draw.text((self.width - 60, self.height - 15), timestamp, fill=0, font=small_font)
            
            # Display the image
            self.epd.display_1Gray(self.epd.getbuffer(image))
            logger.debug(f'Display updated: epoch={epoch_count}, net={network_status}')
            return True
            
        except Exception as e:
            logger.error(f'Failed to update display: {e}')
            return False
    
    def shutdown(self):
        """Shutdown the display."""
        if self.initialized:
            try:
                self.epd.shutdown()
                logger.info('E-Ink display shutdown')
            except:
                pass

def get_battery_level():
    """Get battery level from PiSugar (if available)."""
    try:
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect('/tmp/pisugar-server.sock')
        s.send(b'get battery\n')
        response = s.recv(1024).decode().strip()
        s.close()
        # Parse response like "battery: 85%"
        if 'battery:' in response:
            return int(response.split(':')[1].replace('%', '').strip())
    except:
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
            return f'{days}d {hours}h'
        elif hours > 0:
            return f'{hours}h {minutes}m'
        else:
            return f'{minutes}m'
    except:
        return 'unknown'

if __name__ == '__main__':
    # Test the display
    logging.basicConfig(level=logging.INFO)
    
    display = PwonagotchiDisplay()
    if display.init():
        print('Display initialized, showing test status...')
        
        battery = get_battery_level()
        uptime = get_uptime()
        
        display.update_status(
            epoch_count=1,
            network_status='connected',
            scan_results='3 targets',
            battery_level=battery,
            uptime=uptime
        )
        
        print('Display updated. Press Ctrl+C to exit.')
        try:
            while True:
                time.sleep(5)
        except KeyboardInterrupt:
            display.shutdown()
