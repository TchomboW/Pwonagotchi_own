# Onboard monitor mode on the Pi Zero 2 W (nexmon)

Goal: make 802.11 handshake capture work on the Pwonagotchi's **onboard**
Wi-Fi (no USB adapter) by giving `wlan0` monitor mode via **nexmon** (patched
Broadcom/Cypress firmware + driver).

## The hardware

- Board: **Raspberry Pi Zero 2 W** (RP3A0 package).
- Wi-Fi chip: **Cypress/Broadcom BCM43436s** (reports via brcmfmac as
  `brcmfmac43436`). Stock Raspberry Pi OS advertises only
  `IBSS/managed/AP/P2P` interface modes — **no monitor mode** — which is why
  `cracker.py` falls back to "needs a USB monitor-mode adapter".

## Feasibility findings (researched 2026-12-27)

| Finding | Detail | Impact |
|---|---|---|
| nexmon targets this chip | nexmon lists `bcm43436b0`, firmware `9.88.4.65` for the Zero 2 W | Monitor mode is *possible* |
| …but pinned to kernel 5.10 | The upstream nexmon table targets Raspberry Pi OS **kernel 5.10**; it fails to load on current **6.x** kernels (undefined-symbol errors). nexmon is very kernel-picky. | Manual nexmon on a 6.x kernel is **not viable** |
| Kali DKMS solves the kernel pin | Kali ships **`brcmfmac-nexmon-dkms`** (rebuilds the patched driver against the *host* kernel on install) + **`firmware-nexmon`** (patched firmware). Kali's tested list includes the **Zero 2 W (43436s)**. | Viable path = **Kali**, not stock RPi OS / Debian |
| Injection is unstable | Testers report the nexmon driver **crashes after ~50–200 injected packets** on the Zero 2. | **Passive capture works; deauth (injection) is unreliable** |
| 512 MB RAM | Kali + the daemon + an on-device Rust build thrash swap on 512 MB. | **Cross-compile** the engine; add swap; avoid on-device `cargo build` |

### Decision

**Reflash the Pi to Kali ARM and use the nexmon DKMS packages.** Passive
handshake capture is the primary goal and should work; treat onboard **deauth
as best-effort** (the Rust engine's whitelist/own-uplink guards still apply).

## Install (on Kali, once booted)

```bash
sudo apt update
sudo apt install -y brcmfmac-nexmon-dkms firmware-nexmon
sudo reboot
# after reboot, bring up a monitor interface (airmon-ng -> wlan0mon):
sudo airmon-ng check kill
sudo airmon-ng start wlan0        # creates wlan0mon
iw dev                            # confirm wlan0mon in 'type monitor'
```

Then set `wifi.monitor_iface` to `wlan0mon` in `config.json`. The orchestrator
runs a **monitor preflight** (`iw phy` monitor support + `nexutil` presence) and
logs loudly if nexmon is missing — it no longer silently no-ops.

`scripts/install_nexmon.sh` automates the apt + airmon steps and verifies.

## Caveats (keep expectations honest)

- **Deauth may crash the driver** after a burst — capture-only is the reliable mode.
- **512 MB RAM** is tight on Kali; use a minimal image and cross-compiled binary.
- Reflashing **wipes the SD**; the project lives on GitHub, back up `config.json` first.

## Sources

- nexmon (seemoo-lab): https://github.com/seemoo-lab/nexmon
- nexmon fork (jayofelony, pwnagotchi): https://github.com/jayofelony/nexmon
- Pi Forums — Zero 2 monitor mode / kernel 5.10 vs 6.x: https://forums.raspberrypi.com/viewtopic.php?t=392722
- Kali Wi-Fi packages (brcmfmac-nexmon-dkms / firmware-nexmon): https://www.kali.org/blog/raspberry-pi-wi-fi-glow-up/
- Kali downloads (RPi images): https://www.kali.org/get-kali/
- Pi Zero 2 W chipset & monitor mode: https://picockpit.com/raspberry-pi/raspberry-pi-zero-2-w-wifi-chipset-speeds-monitor-mode/
