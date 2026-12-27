# When your USB monitor-mode adapter arrives

The device is complete and running; the only thing it lacks is a Wi-Fi interface
that supports **monitor mode + injection** (the onboard Zero 2 W chip does not,
without nexmon — see `NEXMON_MONITOR_MODE.md`). Add a USB adapter and capture/
deauth light up. No reflash, nothing else changes — the Rust daemon, the e-ink
face, SSH, all stay exactly as they are.

## Adapters that just work (Linux monitor mode + injection)
- **Atheros AR9271** (e.g. TP-Link TL-WN722N **v1**, Alfa AWUS036NHA) — 2.4 GHz,
  rock-solid, kernel driver `ath9k_htc`, no drivers to install.
- **RTL8812AU** (Alfa AWUS036ACH) — 2.4/5 GHz, needs the `8812au` dkms driver.

AR9271 is the simplest: plug-and-play on the current OS, 2.4 GHz is all the
Zero 2 W uses anyway.

## Bring it up (I do this in ~2 minutes over SSH)
```sh
ssh pi@192.168.1.183
# 1. find the adapter's interface name (it will NOT be wlan0 = onboard)
iw dev            # look for a second wlanN / wlxXXenumerated by the dongle
# 2. point the daemon at it
cd ~/Pwonagotchi_own
# edit config.json: "monitor_iface": "<that name>"   (currently "wlan1")
# 3. restart; the daemon's preflight verifies monitor capability and starts capture
sudo systemctl restart pwon-rust-daemon.service
journalctl -u pwon-rust-daemon -f   # watch recon/capture replace "recon idle"
```
If the adapter enumerates as `wlan1`, it matches the current config and capture
starts on its own — no edit needed.

## What you'll see working
- `recon idle: iface wlan1 unusable` messages **stop**; recon reports APs.
- `.pcap` handshakes get written; the `CRK …` line on the e-ink shows capture
  activity against your **own** AP (authorized-use only, whitelist honored).
