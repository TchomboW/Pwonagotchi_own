#!/usr/bin/env python3
"""E-ink display bridge for the Rust daemon.

Transitional stage of the single-binary port (docs/ARCHITECTURE_RUST_PORT.md):
`pwon_core daemon` owns the intelligence loop and writes status.json; this thin
runner renders it on the existing PIL e-ink display (pwonagotchi_display.py)
until the display itself is ported to Rust. Battery and uptime are read here;
everything else comes from the daemon. Redraws only when the epoch changes
(e-ink partial refresh is slow and wears the panel).

Env:
  PWN_STATUS_FILE   path to the daemon's status.json (default: status.json)
  PWN_DISPLAY_POLL  seconds between polls (default: 5)
"""
import json
import logging
import os
import time

from pwonagotchi_display import PwonagotchiDisplay, get_battery_level, get_uptime

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [bridge] %(message)s")
log = logging.getLogger("pwon.bridge")

STATUS = os.environ.get("PWN_STATUS_FILE", "status.json")
POLL = float(os.environ.get("PWN_DISPLAY_POLL", "5"))


def main():
    display = PwonagotchiDisplay()
    last_epoch = None
    log.info("display bridge up; watching %s (poll %ss)", STATUS, POLL)
    while True:
        try:
            with open(STATUS) as f:
                st = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(POLL)
            continue
        epoch = st.get("epoch")
        if epoch != last_epoch:  # redraw only on change
            last_epoch = epoch
            try:
                display.update_status(
                    epoch_count=epoch or 0,
                    network_status=st.get("network_status", ""),
                    scan_results=st.get("scan_results", ""),
                    battery_level=get_battery_level(),
                    uptime=get_uptime(),
                    aps_count=st.get("aps_count", 0),
                    crack_info=st.get("crack_info", ""),
                )
            except Exception as e:  # never let a draw error kill the bridge
                log.error("display update failed: %s", e)
        time.sleep(POLL)


if __name__ == "__main__":
    main()
