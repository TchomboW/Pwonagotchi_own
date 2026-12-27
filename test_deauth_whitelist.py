#!/usr/bin/env python3
"""Unit tests for the deauth whitelist skip logic (orchestrator side)."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.interface import deauth_target_whitelisted, _looks_like_mac


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"ok: {msg}")


# BSSID whitelist — case-insensitive
check(deauth_target_whitelisted("aa:bb:cc:dd:ee:ff", "Shop", ["AA:BB:CC:DD:EE:FF"]),
      "BSSID match is case-insensitive")
check(not deauth_target_whitelisted("11:22:33:44:55:66", "Shop", ["aa:bb:cc:dd:ee:ff"]),
      "non-whitelisted BSSID is not skipped")

# SSID whitelist
check(deauth_target_whitelisted("11:22:33:44:55:66", "MyHomeNetwork", ["MyHomeNetwork"]),
      "SSID match skips")
check(not deauth_target_whitelisted("11:22:33:44:55:66", "Neighbour", ["MyHomeNetwork"]),
      "different SSID is not skipped")

# associated AP (own uplink) always skipped, even when not in the whitelist
check(deauth_target_whitelisted("de:ad:be:ef:00:01", "Uplink", [], assoc_bssid="DE:AD:BE:EF:00:01"),
      "own associated BSSID is auto-skipped")
check(deauth_target_whitelisted("de:ad:be:ef:00:99", "HomeWifi", [], assoc_ssid="HomeWifi"),
      "own associated SSID is auto-skipped")

# nothing configured and not associated -> not skipped
check(not deauth_target_whitelisted("de:ad:be:ef:00:02", "Target", []),
      "unlisted AP with no association is deauthable")

# MAC classifier
check(_looks_like_mac("aa:bb:cc:dd:ee:ff"), "valid MAC recognised")
check(not _looks_like_mac("MyHomeNetwork"), "SSID not treated as MAC")
check(not _looks_like_mac("aa:bb:cc:dd:ee"), "short MAC rejected")

print("ALL PASS")
