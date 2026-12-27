#!/usr/bin/env bash
# Install nexmon monitor-mode support on Kali (Raspberry Pi Zero 2 W, BCM43436s)
# and bring up a monitor interface. See docs/NEXMON_MONITOR_MODE.md.
# Run on the Pi (Kali) with sudo. Safe to re-run (idempotent-ish).
set -euo pipefail

say(){ printf '\n== %s\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

say "1/5 verifying this is Kali (nexmon DKMS packages live there)"
. /etc/os-release 2>/dev/null || true
case "${ID:-}${ID_LIKE:-}" in
  *kali*) echo "  Kali detected: ${PRETTY_NAME:-?}";;
  *) echo "  WARNING: not Kali (${PRETTY_NAME:-unknown}). The brcmfmac-nexmon-dkms"
     echo "  and firmware-nexmon packages are Kali-provided; this may fail."
     echo "  Continuing in 5s (Ctrl-C to abort)..."; sleep 5;;
esac

say "2/5 installing nexmon driver (DKMS) + patched firmware"
apt-get update
apt-get install -y brcmfmac-nexmon-dkms firmware-nexmon iw aircrack-ng

say "3/5 confirming the patched driver module is present"
modinfo brcmfmac 2>/dev/null | grep -iE 'filename|version' || true

say "4/5 bringing up a monitor interface (wlan0 -> wlan0mon)"
if command -v airmon-ng >/dev/null; then
  airmon-ng check kill || true
  airmon-ng start wlan0 || true
fi

say "5/5 verifying monitor capability"
if iw phy | grep -q '\* monitor'; then
  echo "  OK: a phy advertises monitor mode"
else
  echo "  FAIL: no phy advertises monitor mode."
  echo "  -> reboot after install, then re-run; nexmon may need a reboot to load."
fi
echo "  monitor interfaces:"; iw dev | awk '/Interface/{i=$2} /type monitor/{print "    "i}'
command -v nexutil >/dev/null && echo "  nexutil: present" || echo "  nexutil: MISSING (install nexmon tools)"

cat <<NOTE

Next:
  - If a reboot is needed, 'sudo reboot' then re-run this script.
  - Set wifi.monitor_iface to the monitor interface above (usually 'wlan0mon')
    in /home/kali/Pwonagotchi_own/config.json (or wherever the repo is cloned).
  - Deauth/injection on this chip is unstable (crashes after ~50-200 packets);
    passive handshake capture is the reliable mode.
NOTE
